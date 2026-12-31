//! Native conversation window, session rail and composer.

mod arts;
mod desk;
mod diff_view;
mod export;
mod hub;
mod hub_machines;
mod hub_subagents;
mod model_tags;
mod onboard;
mod phone;
mod settings_models;
mod skillhub;
mod task_desk;
mod task_layout;
pub mod theme;
mod trajectory_view;
mod waterfall;
mod workspace_changes;

use std::borrow::Cow;
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};

use rune::{
    Anim, Beat, Color, Curve, Cx, Easing, Effect, El, Family, GrowthSpec, HasPopup, Icon, LoopSpec,
    Pixels, ScrollSpec, Sequence, SurfaceFit, TextEdit, TextStyle, Transition, col, el, row, text,
    text_input,
};
use rune_kit::{CodeFrame, Kit, Markdown, ScrollBar};
use serde_json::{Map, Value};

use crate::app::ClarifyForm;
use crate::app::knowledge::{BaseMark, BaseTab, PAGE_SIZE};
use crate::app::{
    ASK_CLIP_LINES, Action, AgentFilter, AgentGridEntry, AvatarStyle, ChannelEdit, ChannelQrPhase,
    ChannelShown, ChannelTab, ConfirmTone, Connection, CronEdit, DATE_GAP_MINUTES, DeskChange,
    DeskPane, DeskPaneKind, Entry, ExtAgentsTab, HUB_CATEGORIES, HubScope, HubSort, ImportRowKind,
    KnowledgeAddKind, KnowledgeMenuPanel, Lightbox, MachineConnectStopped, MoveOn, NoticeAction,
    PERMISSION_TIERS, ProjectPickerOwner, ProvFilter, Role, RoleValue, SavedRule, SearchMatch,
    SettingsTab, SkillFilter, SkillsTab, SkillsView, State, SubagentOrb, TaskBoardView, Theme,
    UpgradeCard, ask_is_clipped, channel_console_url, channel_scan_login, channel_shown,
    chat_context_pin, chat_effort, chat_iter_cap, current_chat_provider, fmt_count,
    format_token_count, guess_model_kind, hub_dir_name, hub_scope_label, hub_sorted, is_http_url,
    is_image_path, looks_binary, model_bare_id, model_kind_of, model_own_id, model_same,
    model_type_fallback, model_type_key, provider_kind, provider_needs_key, provider_rows,
    provider_takes_base, provider_takes_key, role_clearable, role_display_name,
    role_everos_missing, role_everos_section, role_follows_chat, role_kind, role_locked,
    role_media_kind, role_name, role_optional, role_provider_name, role_providers, role_use,
    role_value, role_visible, sheet_all_rows, sheet_groups, sheet_kind_counts,
    sheet_picked_effective, sheet_row_name, sheet_shown_rows, sheet_unadded_rows,
    split_attachments, strip_frontmatter, tool_blocker, tool_role_of, web_borrowed_key,
    web_key_on_file, web_vendor, web_vendor_choices, web_vendor_label, web_vendor_serves_pictures,
    web_vendor_url,
};
use crate::clock::{self, Moment};
use crate::cron::Freq;
use crate::icons;
use crate::protocol::{
    AgentPluginRow, Approval, BrowserTab, BugReportItem, ChannelRow, ClarifyQuestion,
    ConfirmRequest, ConnectProbe, CredentialRequest, CronJob, CtxParts, Decision, Deliverable,
    DirectTurn, ExtAgentRow, ExtSkill, ExtTool, FsDirsReply, Grant, HubItem, InstanceRow,
    KnowledgeBase, KnowledgeChunk, KnowledgeDocument, KnowledgeHit, MachineRow, McpServer,
    MemoryItem, MemoryStats, PresetChoice, ProviderModels, Remedy, SearchHit, Session,
    SessionOrigin, SubagentInstanceModeReply, TaskBoardCard, TaskNode, TaskRow, TaskStepRow,
    TrajectoryBlockDescriptor, TrajectoryEntry, TrajectoryTurn,
};

use diff_view::*;
use phone::*;
use settings_models::*;
use skillhub::{hub_body, hub_detail_modal, hub_install_modal, hub_remove_confirm_modal};
use theme::*;
use theme::{
    AMBER as GOLD, HOVER as WASH, INK as BASE, LINE as RULE, MARK_PLATE as PLATE, MOSS as GREEN,
    SIDE_BG as RAIL, SURFACE as PANEL,
};
use workspace_changes::*;

/// The ring the web client draws: a 20-unit box, a circle of 7.6 units in
/// it, and a stroke of 3.4. The fill runs from the top, clockwise, for the
/// share the window is filled.
const RING_CENTER: f64 = 10.0;
const RING_RADIUS: f64 = 7.6;
const RING_STROKE: f64 = 3.4;

/// The width below which the shell folds to one column, the same fold the web
/// client uses: the rail becomes a drawer and a bottom tab bar carries the
/// main views.
const NARROW_WIDTH: f32 = PHONE;
/// How much of a narrow window the rail drawer may cover at most.
const NARROW_RAIL_FRACTION: f32 = 0.86;
/// The phone tab bar's height, its inset from the window edges, and the gap
/// the composer keeps above it.
const PHONE_TAB_BAR_HEIGHT: f32 = 56.0;
const PHONE_TAB_BAR_MARGIN: f32 = 12.0;
const PHONE_DOCK_GAP: f32 = 8.0;

/// The window size and host insets a view is laid out in: the width that
/// decides the phone fold, the safe-area edges, and the software keyboard's
/// bottom overlap.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Layout {
    width: f32,
    height: f32,
    safe_top: f32,
    safe_right: f32,
    safe_bottom: f32,
    safe_left: f32,
    keyboard: f32,
}

impl Layout {
    fn new(width: f32, height: f32, safe: [f32; 4], keyboard: f32) -> Self {
        Self {
            width,
            height,
            safe_top: safe[0].max(0.0),
            safe_right: safe[1].max(0.0),
            safe_bottom: safe[2].max(0.0),
            safe_left: safe[3].max(0.0),
            keyboard: keyboard.max(0.0),
        }
    }

    fn narrow(self) -> bool {
        self.width < NARROW_WIDTH
    }

    fn topbar(self) -> f32 {
        self.safe_top + TOPBAR_HEIGHT
    }

    fn main_width(self, state: &State) -> f32 {
        let rail = if !self.narrow() && state.rail_open {
            state.rail_width
        } else {
            0.0
        };
        (self.width - self.safe_left - self.safe_right - rail).max(0.0)
    }

    fn workspace_width(self, state: &State) -> f32 {
        if self.narrow() {
            return self.width;
        }
        let split = self.main_width(state);
        if self.width <= SPLIT_COMPACT {
            return split;
        }
        let rail = if state.rail_open {
            state.rail_width
        } else {
            0.0
        };
        let pane_max = crate::app::ws_pane_max(self.width, rail);
        let mut width = if state.ws_width.is_finite() {
            state.ws_width
        } else {
            crate::app::WS_WIDTH
        };
        if width > pane_max {
            width = pane_max;
        }
        if state.desk_open && !state.desk_panes.is_empty() {
            let available = crate::app::ws_available_width(split, self.width);
            if width > available {
                width = available;
            }
        }
        width.max(0.0)
    }

    fn chat_width(self, state: &State) -> f32 {
        let width = self.main_width(state) - desk::reserve(state, self);
        if workspace_pane_open(state) {
            (width - self.workspace_width(state)).max(0.0)
        } else {
            width
        }
    }

    fn visible_height(self) -> f32 {
        (self.height - self.keyboard).max(0.0)
    }

    /// The space the conversation keeps under the composer: the phone tab bar
    /// when it stands, else the keyboard when it is up, plus the safe bottom
    /// edge.
    fn bottom_inset(self) -> f32 {
        if self.keyboard > 0.5 {
            let gap = if self.narrow() { 6.0 } else { 0.0 };
            return self.safe_bottom.max(self.keyboard) + gap;
        }
        if self.narrow() {
            return self.safe_bottom + PHONE_TAB_BAR_MARGIN + PHONE_TAB_BAR_HEIGHT + PHONE_DOCK_GAP;
        }
        self.safe_bottom
    }

    fn tab_bar_bottom(self) -> f32 {
        PHONE_TAB_BAR_MARGIN + self.safe_bottom
    }

    fn shows_tab_bar(self, state: &State) -> bool {
        self.narrow() && self.keyboard <= 0.5 && !state.nav_drawer_open && phone_tabs_visible(state)
    }
}

/// A rail drawer's width: the rail's own width, capped so a strip of the
/// conversation stays visible beside it.
fn rail_drawer_width(rail_width: f32, window_width: f32) -> f32 {
    rail_width.clamp(0.0, (window_width * NARROW_RAIL_FRACTION).max(0.0))
}

/// Whether the composer dock folds its chips to marks: on a phone, and beside a
/// standing rail in a window too small for the full row.
fn compact_dock(layout: Layout, state: &State) -> bool {
    layout.narrow() || layout.chat_width(state) < 700.0
}

fn any_page_open(state: &State) -> bool {
    state.export_open
        || state.onboard_open
        || state.trajectory_open
        || state.extagents_open
        || state.knowledge_open
        || state.memory_open
        || state.tasks_open
        || state.skills_open
        || state.settings_open
}

fn full_page_open(state: &State) -> bool {
    any_page_open(state) || state.lightbox.is_some() || state.preview_page.is_some()
}

static LIGHT: AtomicBool = AtomicBool::new(false);
static MOTION: AtomicBool = AtomicBool::new(false);

fn light_mode() -> bool {
    LIGHT.load(Ordering::Relaxed)
}

pub(crate) fn motion_allowed() -> bool {
    MOTION.load(Ordering::Relaxed)
}

fn hover_fade() -> Anim {
    Anim::new(Curve::tween(
        if motion_allowed() { 0.12 } else { 0.0 },
        Easing::EASE_OUT,
    ))
}

fn label(value: impl Into<String>, size: f32, weight: f32, ink: Tone) -> El {
    let value = crate::i18n::localize(value.into());
    text(value.clone())
        .font(TextStyle::new(size, weight).lh(size + 6.0))
        .color(color(ink))
        .help_when_truncated(value)
}

fn dotted(a: &str, b: &str) -> String {
    crate::i18n::fill("{a} \u{b7} {b}", &[("a", a), ("b", b)])
}

fn dashed(a: &str, b: &str) -> String {
    crate::i18n::fill("{a} - {b}", &[("a", a), ("b", b)])
}

fn coloned(a: &str, b: &str) -> String {
    crate::i18n::fill("{a}: {b}", &[("a", a), ("b", b)])
}

fn spaced(a: &str, b: &str) -> String {
    crate::i18n::fill("{a} {b}", &[("a", a), ("b", b)])
}

fn triple(a: &str, b: &str, c: &str) -> String {
    crate::i18n::fill("{a} {b} {c}", &[("a", a), ("b", b), ("c", c)])
}

fn in_parens(title: &str, value: &str) -> String {
    crate::i18n::fill("{title} ({count})", &[("title", title), ("count", value)])
}

fn comma_sep(a: &str, b: &str) -> String {
    crate::i18n::fill("{label}, {value}", &[("label", a), ("value", b)])
}

/// A word from the shared catalogue under its key, in the reader's language.
fn shared_word(key: &str, fallback: &str) -> String {
    crate::i18n::shared(key).unwrap_or_else(|| fallback.to_owned())
}

/// A composed sentence from the shared catalogue under its key.
fn shared_fill(key: &str, fallback: &str, args: &[(&str, &str)]) -> String {
    if crate::i18n::shared(key).is_none() {
        return fallback.to_owned();
    }
    crate::i18n::shared_fill(key, args)
}

/// A label already resolved through the shared catalogue: it is not looked up
/// again, since a Chinese word can itself equal an English key.
fn shared_plain(key: &str, fallback: &str, size: f32, weight: f32, ink: Tone) -> El {
    plain(shared_word(key, fallback), size, weight, ink)
}

fn shared_fill_plain(
    key: &str,
    fallback: &str,
    args: &[(&str, &str)],
    size: f32,
    weight: f32,
    ink: Tone,
) -> El {
    plain(shared_fill(key, fallback, args), size, weight, ink)
}

/// The product mark, drawn from the repository's own PNG.
fn raven_mark(size: f32) -> El {
    static MARK: std::sync::OnceLock<rune::Pixels> = std::sync::OnceLock::new();
    let pixels = MARK.get_or_init(|| {
        let (width, height, rgba) =
            crate::rpc::decode_image_bytes(include_bytes!("../assets/raven.png"))
                .expect("valid raven mark");
        rune::Pixels::from_rgba(width, height, rgba)
    });
    el().size(size, size).pixels_fit(pixels, SurfaceFit::Fit)
}

/// A quiet square icon button, the way the header chores are drawn.
fn ghost_icon(
    key: &str,
    icon: &'static Icon,
    title: &str,
    help: &str,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let control = row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(enabled)
        .disabled(!enabled)
        .size(28.0, 28.0)
        .center()
        .radius(8.0)
        .press_scale(0.96)
        .child(glyph(icon, 16.0, MUTED))
        .help(help.to_owned());
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

/// A compact segmented control: the selected half sits on raised paper.
fn segmented_control(key: &str, items: Vec<El>) -> El {
    let mut bar = row()
        .key(key)
        .h(32.0)
        .padding(2.0)
        .gap(2.0)
        .center_y()
        .radius(8.0)
        .fill(color(RAIL))
        .border_sides([1.0; 4], color(RULE));
    for item in items {
        bar = bar.child(item);
    }
    bar
}

/// One choice of a segmented control.
fn segmented_item(
    key: &str,
    title: &str,
    selected: bool,
    icon: Option<&'static Icon>,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let ink = if selected { TEXT } else { MUTED };
    let mut control = row()
        .key(key)
        .role("button")
        .label(title)
        .checked(selected)
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .h(28.0)
        .px(10.0)
        .gap(5.0)
        .center()
        .radius(6.0)
        .fill(if selected {
            color(WASH)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .press_scale(0.98);
    if let Some(icon) = icon {
        control = control.child(glyph(icon, 14.0, ink));
    }
    control = control.child(label(
        title,
        13.0,
        if selected { 600.0 } else { 450.0 },
        ink,
    ));
    control.on_press(action)
}

/// The title row every module page starts with: 18/600 at the left, what the
/// page offers beside it on the right, and its close mark.
fn page_bar(
    title: &str,
    end: Vec<El>,
    close_key: &str,
    close_action: impl Fn(&mut State) + 'static,
) -> El {
    let bar = row()
        .key("page-bar")
        .w_full()
        .min_h(33.0)
        .flex_wrap()
        .center_y()
        .justify_between()
        .gap(12.0)
        .child(
            label(title, FS_PAGE, 600.0, TEXT)
                .font(TextStyle::new(FS_PAGE, 600.0).lh(27.0))
                .self_start()
                .mt(3.0)
                .grow(1.0)
                .shrink()
                .truncate(),
        );
    let mut end_row = row().center_y().gap(12.0);
    for item in end {
        end_row = end_row.child(item);
    }
    end_row = end_row.child(ghost_icon(
        close_key,
        &icons::CLOSE,
        &shared_word("gui.close", "Close"),
        &shared_word("gui.close", "Close"),
        true,
        close_action,
    ));
    bar.child(end_row)
}

/// One tab of a segmented tab strip: the strip's selected tab reads as the
/// current one.
fn segmented_tab(
    key: &str,
    title: &str,
    selected: bool,
    icon: Option<&'static Icon>,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let ink = if selected { TEXT } else { MUTED };
    let mut control = row()
        .key(key)
        .role("tab")
        .label(title)
        .checked(selected)
        .focusable(true)
        .h(28.0)
        .px(10.0)
        .gap(5.0)
        .center()
        .radius(6.0)
        .fill(if selected {
            color(WASH)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .press_scale(0.98);
    if let Some(icon) = icon {
        control = control.child(glyph(icon, 14.0, ink));
    }
    control = control.child(label(
        title,
        13.0,
        if selected { 600.0 } else { 450.0 },
        ink,
    ));
    control.on_press(action)
}

fn workspace_tab(
    key: &str,
    title: &str,
    selected: bool,
    icon: &'static Icon,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let ink = if selected { TEXT } else { MUTED };
    let mut control = row()
        .key(key)
        .role("tab")
        .label(title)
        .checked(selected)
        .focusable(true)
        .h(28.0)
        .px(7.0)
        .gap(5.0)
        .center()
        .radius(7.0)
        .fill(if selected {
            color(RAISED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(RAISED))
        .child(glyph(icon, 15.0, ink));
    if selected {
        control = control.child(label(title, 12.5, 400.0, ink));
    }
    control.on_press(action)
}

fn provider_monogram(name: &str, slug: &str) -> String {
    name.chars()
        .find(|ch| ch.is_alphanumeric())
        .or_else(|| slug.chars().find(|ch| ch.is_alphanumeric()))
        .map(|ch| ch.to_uppercase().collect())
        .unwrap_or_else(|| "?".into())
}

fn provider_mark(state: &State, name: &str, slug: &str, size: f32) -> El {
    let dark = !LIGHT.load(Ordering::Relaxed);
    let radius = (size * 10.0 / 44.0).max(3.0);
    if let Some(bytes) = crate::brand::provider_icon(slug, dark) {
        let key = format!(
            "provider:{slug}:{}:{size:.1}",
            if dark { "dark" } else { "light" }
        );
        if let Some(pixels) = crate::brand::cached_pixels(state, &key, bytes, Some(size)) {
            return el()
                .key(format!("provider-mark-{slug}"))
                .size(size, size)
                .radius(radius)
                .a11y_hidden()
                .pixels_fit(&pixels, SurfaceFit::Fit);
        }
    }
    col()
        .size(size, size)
        .center()
        .radius(radius)
        .fill(color(WASH))
        .border_sides([1.0; 4], color(RULE))
        .child(label(
            provider_monogram(name, slug),
            size * 0.45,
            650.0,
            GOLD,
        ))
}

fn agent_mark_el(
    state: &State,
    preset: Option<&str>,
    own: bool,
    agent: Option<&str>,
    activity: &str,
    hovered: bool,
    size: f32,
    key: String,
) -> El {
    if let Some(file) = crate::brand::mark_file(preset, own, agent) {
        if own && activity != "still" {
            let moving =
                motion_allowed() && (activity == "live" || (activity == "hover" && hovered));
            if let Some(pixels) =
                crate::brand::avatar_image(state, file, state.avatar_style, moving, size)
            {
                return el()
                    .key(key)
                    .size(size, size)
                    .a11y_hidden()
                    .pixels_fit(&pixels, SurfaceFit::Fit);
            }
        }
        if let Some(pixels) = crate::brand::mark_image(state, file, size * 0.7) {
            return col()
                .key(key)
                .size(size, size)
                .center()
                .radius(size * 0.25)
                .fill(color(PLATE))
                .a11y_hidden()
                .child(
                    el().size(size * 0.7, size * 0.7)
                        .pixels_fit(&pixels, SurfaceFit::Fit),
                );
        }
    }
    let mono = agent
        .map(|name| orb_monogram(name))
        .unwrap_or_else(|| "?".to_owned());
    col()
        .key(key)
        .size(size, size)
        .center()
        .radius(size * 0.25)
        .fill(color(PLATE))
        .a11y_hidden()
        .child(label(mono, size * 0.4, 650.0, Tone::fixed(0x2b2620)))
}

fn button_el(key: &str, title: &str, primary: bool, enabled: bool) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let title = title.as_str();
    let (bg, hover, ink) = button_colors(primary, enabled);
    row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(enabled)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .disabled(!enabled)
        .h(36.0)
        .px(13.0)
        .center()
        .radius(CTL_R)
        .fill(color(bg))
        .hover_fill(color(hover))
        .press_fill(color(if primary { GO_PRESS } else { SELECTED }))
        .press_scale(0.97)
        .child(label(title, FS_CTL, 600.0, ink))
}

fn button(
    key: &str,
    title: &str,
    primary: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let control = button_el(key, title, primary, enabled);
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

/// A button whose action needs the host: the clipboard, the window, the
/// transaction itself.
fn button_tx(
    key: &str,
    title: &str,
    primary: bool,
    enabled: bool,
    action: impl Fn(&mut State, &mut rune::Tx) + 'static,
) -> El {
    let control = button_el(key, title, primary, enabled);
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

/// A caption-only button, for the small actions that sit inside a dense line.
fn caption_button(
    key: &str,
    title: &str,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let title = title.as_str();
    let control = row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(enabled)
        .disabled(!enabled)
        .h(20.0)
        .px(6.0)
        .center()
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(label(title, 10.5, 600.0, MUTED));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

/// A caption-only button whose action needs the host.
fn caption_button_tx(
    key: &str,
    title: &str,
    enabled: bool,
    action: impl Fn(&mut State, &mut rune::Tx) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let title = title.as_str();
    let control = row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(enabled)
        .disabled(!enabled)
        .h(20.0)
        .px(6.0)
        .center()
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(label(title, 10.5, 600.0, MUTED));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn glyph(icon: &'static Icon, size: f32, ink: Tone) -> El {
    rune::icon(icon, size).color(color(ink))
}

fn spinner(size: f32, ink: Tone) -> El {
    let icon = glyph(&icons::LOADING, size, ink);
    if motion_allowed() {
        icon.looping(LoopSpec::rotation(1.1))
    } else {
        icon
    }
}

const PULSE_160: &[Beat] = &[
    Beat::new(0.0).opacity(1.0).scale(1.0),
    Beat::new(0.8)
        .opacity(0.3)
        .scale(0.75)
        .easing(Easing::EASE_IN_OUT),
    Beat::new(1.6)
        .opacity(1.0)
        .scale(1.0)
        .easing(Easing::EASE_IN_OUT),
];

const BREATHE_140: &[Beat] = &[
    Beat::new(0.0).opacity(1.0).scale(1.0),
    Beat::new(0.7)
        .opacity(0.25)
        .scale(0.8)
        .easing(Easing::EASE_IN_OUT),
    Beat::new(1.4)
        .opacity(1.0)
        .scale(1.0)
        .easing(Easing::EASE_IN_OUT),
];

fn appear() -> Transition {
    if motion_allowed() {
        Transition::offset(0.0, -4.0).combined(Transition::opacity())
    } else {
        Transition::none()
    }
}

/// An anchored composer popover arriving from its lower-right corner: the
/// React pop entrance (170 ms fade, 360 ms bounce), with Rune's uniform scale
/// standing in for the CSS two-axis squash.
fn pop_overlay(el: El) -> El {
    if !motion_allowed() {
        return el.transition(Transition::none());
    }
    let origin = rune::Vec2::new(1.0, 1.0);
    let enter = Transition::scale_anchor(0.86, origin)
        .combined(Transition::offset(0.0, 6.0))
        .combined(Transition::opacity());
    let bounce = Easing::cubic(0.2, 1.45, 0.35, 1.0);
    el.transition(Transition::asymmetric(enter, enter))
        .transition_motion(
            Curve::tween(0.36, bounce),
            Curve::tween(0.15, Easing::EASE_IN),
        )
        .transition_opacity_motion(
            Curve::tween(0.17, Easing::EASE),
            Curve::tween(0.15, Easing::EASE_IN),
        )
}

/// A tab panel or page section arriving: 8 points up and a fade on the shared
/// 240 ms ease-out curve, the React panel entrance.
fn panel_entrance(el: El) -> El {
    if !motion_allowed() {
        return el.transition(Transition::none());
    }
    let ease = Easing::cubic(0.22, 1.0, 0.36, 1.0);
    let enter = Transition::offset(0.0, 8.0).combined(Transition::opacity());
    el.transition(Transition::asymmetric(enter, Transition::none()))
        .transition_motion(Curve::tween(0.24, ease), Anim::INSTANT)
        .transition_opacity_motion(Curve::tween(0.24, ease), Anim::INSTANT)
}

/// A square button that carries only its mark: the name and the tooltip keep
/// it usable without a caption.
fn icon_button(
    key: &str,
    icon: &'static Icon,
    title: &str,
    primary: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let (bg, hover, ink) = button_colors(primary, enabled);
    let control = row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .focusable(enabled)
        .disabled(!enabled)
        .size(36.0, 36.0)
        .center()
        .radius(CTL_R)
        .fill(color(bg))
        .hover_fill(color(hover))
        .press_fill(color(if primary { GO_PRESS } else { SELECTED }))
        .press_scale(0.97)
        .child(glyph(icon, 17.0, ink))
        .help(title.clone());
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

/// A rail nav row: a transparent line of the same shape as a session row.
fn rail_row(
    key: &str,
    icon: &'static Icon,
    title: &str,
    current: bool,
    badge: Option<El>,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = title.to_owned();
    let mut control = row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .w_full()
        .h(32.0)
        .px(8.0)
        .gap(8.0)
        .center_y()
        .radius(8.0)
        .fill(if current {
            color(RAIL_ON)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(RAIL_HOVER))
        .press_scale(0.99)
        .child(glyph(icon, 16.0, if current { TEXT } else { MUTED }))
        .child(
            label(
                title.as_str(),
                FS_RAIL,
                if current { 500.0 } else { 400.0 },
                if current { RAIL_INK_ON } else { RAIL_INK },
            )
            .grow(1.0)
            .shrink()
            .truncate(),
        );
    if current {
        control = control
            .current(rune::Current::True)
            .focus_ring(2.0, -2.0, color(AMBER))
            .border_sides([0.0, 0.0, 0.0, 3.0], color(FOCUS_WARM));
    }
    if let Some(badge) = badge {
        control = control.child(badge);
    }
    control.on_press(action)
}

/// The count of what waits on the reader, on the row that says where it
/// waits. Nothing at zero: a row that waits for nothing says so by being
/// quiet.
fn rail_badge(count: usize) -> Option<El> {
    if count == 0 {
        return None;
    }
    let name = shared_fill(
        "gui.tasks.page.badge",
        "{n} need you",
        &[("n", &count.to_string())],
    );
    Some(
        row()
            .key("rail-badge")
            .role("status")
            .label(name.as_str())
            .h(17.0)
            .min_w(18.0)
            .px(6.0)
            .radius(9.0)
            .fill(color(AMBER))
            .child(mono_label(count.to_string(), 11.0, 600.0, INK_ON_AMBER)),
    )
}
/// A pill button that carries a mark before its caption.
fn button_with_icon(
    key: &str,
    icon: &'static Icon,
    title: &str,
    primary: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let title = title.as_str();
    let (bg, hover, ink) = button_colors(primary, enabled);
    let control = row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(enabled)
        .disabled(!enabled)
        .h(36.0)
        .px(13.0)
        .gap(7.0)
        .center()
        .radius(CTL_R)
        .fill(color(bg))
        .hover_fill(color(hover))
        .press_fill(color(if primary { GO_PRESS } else { SELECTED }))
        .press_scale(0.97)
        .child(glyph(icon, 15.0, ink))
        .child(label(title, FS_CTL, 600.0, ink));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn session_row(state: &State, entry: &Session) -> El {
    let selected = state
        .selected
        .as_ref()
        .is_some_and(|current| current.id == entry.id);
    let enabled = state.can_open() && !selected;
    let id = entry.id.clone();
    let editing = state.rail_edit.as_deref() == Some(id.as_str());
    let menu_open = state.rail_menu.as_deref() == Some(id.as_str());
    let naming = state.session_is_naming(&id);
    let row_label = if naming {
        shared_word("gui.sess.naming", "Naming this session")
    } else {
        entry.label()
    };
    let title: El = if editing {
        text_input(&state.rail_edit_text, TextStyle::new(14.0, 450.0))
            .key(format!("session-rename-{id}"))
            .label(crate::i18n::localize("Session title".into()))
            .grow(1.0)
            .h(28.0)
            .px(8.0)
            .color(color(TEXT))
            .on_edit(|s: &mut State| &mut s.rail_edit_text)
            .on_submit(|s: &mut State, _| s.commit_row_rename())
    } else if naming {
        naming_bar(format!("session-naming-{id}"), 116.0, 11.0)
    } else {
        label(
            entry.label(),
            FS_RAIL,
            if selected { 500.0 } else { 400.0 },
            if selected { RAIL_INK_ON } else { RAIL_INK },
        )
        .grow(1.0)
        .shrink()
        .truncate()
    };
    let asking = state.waiting_in(&entry.id);
    let unread = if selected {
        None
    } else {
        state.unread(&entry.id)
    };
    let signal = if asking {
        Some("ask")
    } else if entry.running {
        Some("run")
    } else if unread == Some(crate::app::Unread::Failed) {
        Some("err")
    } else if unread == Some(crate::app::Unread::Done) {
        Some("done")
    } else {
        None
    };
    let mut item = row()
        .key(format!("session-{}", entry.id))
        .role("button")
        .label(row_label)
        .focusable(enabled)
        .h(32.0)
        .center_y()
        .gap(8.0)
        .px(8.0)
        .w_full()
        .radius(CTL_R)
        .fill(if selected {
            color(RAIL_ON)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(if selected { RAIL_ON } else { RAIL_HOVER }))
        .hover_group()
        .child(title);
    if selected {
        item = item
            .current(rune::Current::True)
            .focus_ring(2.0, -2.0, color(AMBER))
            .border_sides([0.0, 0.0, 0.0, 3.0], color(FOCUS_WARM));
    }
    if let Some(signal) = signal {
        let word = match signal {
            "ask" => shared_word("gui.sess.asking", "Waiting on you"),
            "run" => shared_word("gui.sess.running", "Working"),
            "err" => shared_word("gui.sess.failed", "Failed"),
            _ => shared_word("gui.sess.finished", "Finished, unread"),
        };
        let key = if signal == "ask" {
            format!("session-waiting-{}", entry.id)
        } else if matches!(signal, "err" | "done") {
            format!("session-unread-{}", entry.id)
        } else {
            format!("session-state-{}", entry.id)
        };
        let dot = match signal {
            "run" => el().size(6.0, 6.0).radius(3.0).fill(color(GOLD)),
            "done" => el()
                .size(6.0, 6.0)
                .radius(3.0)
                .fill(Color::TRANSPARENT)
                .border_sides([1.5; 4], color(GREEN)),
            "err" => el().size(6.0, 6.0).radius(3.0).fill(color(ERROR)),
            _ => el()
                .size(6.0, 6.0)
                .radius(3.0)
                .fill(color(SKY))
                .box_shadow(shadow(0.0, 0.0, 2.5, color(SKY).alpha(0.30))),
        };
        let dot = if matches!(signal, "run" | "ask") {
            if motion_allowed() {
                dot.looping(LoopSpec::sequence(Sequence::new(PULSE_160).repeating()))
            } else {
                dot
            }
        } else if matches!(signal, "err" | "done") && motion_allowed() {
            let ease = Easing::EASE;
            dot.transition(Transition::scale(0.4))
                .transition_motion(Curve::tween(0.5, ease), Anim::INSTANT)
                .transition_opacity_motion(Curve::tween(0.5, ease), Anim::INSTANT)
        } else {
            dot
        };
        item = item.child(dot.key(key).label(word.as_str()).help(word));
    }
    if enabled {
        let entry = entry.clone();
        item = item.on_press(move |s: &mut State| {
            if s.rail_edit.as_deref() != Some(entry.id.as_str()) {
                s.cancel_row_rename();
            }
            s.close_navigation();
            s.open(Action::Open(entry.clone()));
        });
    }
    let menu_id = id.clone();
    let more = shared_word("gui.sess.more", "More");
    item = item.child(
        row()
            .key(format!("session-menu-{id}"))
            .role("button")
            .label(more.as_str())
            .focusable(true)
            .has_popup(rune::HasPopup::Menu)
            .expanded(menu_open)
            .size(24.0, 24.0)
            .center()
            .radius(6.0)
            .hover_fill(color(WASH))
            .group_opacity(0.0, 1.0)
            .help(more)
            .child(glyph(&icons::MORE, 13.0, MUTED))
            .on_press(move |s: &mut State| s.toggle_row_menu(&menu_id)),
    );
    col()
        .key(format!("session-block-{id}"))
        .w_full()
        .gap(4.0)
        .child(item)
}

fn session_menu_item<F>(key: &str, title: &str, bad: bool, action: F) -> El
where
    F: Fn(&mut State, &mut rune::Tx) + 'static,
{
    let ink = if bad { CLAY } else { TEXT };
    row()
        .key(key)
        .role("menuitem")
        .label(title)
        .focusable(true)
        .w_full()
        .h(31.0)
        .px(11.0)
        .center_y()
        .radius(8.0)
        .hover_fill(color(WASH))
        .child(label(title.to_owned(), 13.0, 450.0, ink))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
            s.close_rail_menu();
            action(s, tx);
        })
}

/// A row's own menu: what the reader can do to that conversation, hung from
/// its button as an anchored popover.
fn session_menu_layer(state: &State, light: bool) -> Vec<El> {
    let mut layer = Vec::new();
    let Some(id) = state.rail_menu.as_deref() else {
        return layer;
    };
    let Some(entry) = state.sessions.iter().find(|entry| entry.id == id) else {
        return layer;
    };
    let id = entry.id.clone();
    let pinned = entry.pinned;
    let imported = entry.origin() == SessionOrigin::Imported;
    let mut menu = col()
        .key(format!("session-menu-list-{id}"))
        .w_full()
        .gap(0.0);
    let rename_id = id.clone();
    menu = menu.child(session_menu_item(
        &format!("session-menu-rename-{id}"),
        &shared_word("gui.sess.rename", "Rename"),
        false,
        move |s: &mut State, tx: &mut rune::Tx| s.row_menu_rename(&rename_id, tx),
    ));
    if !imported {
        let pin_id = id.clone();
        let pin_title = if pinned {
            shared_word("gui.sess.unpin", "Unpin")
        } else {
            shared_word("gui.sess.pin", "Pin to top")
        };
        menu = menu.child(session_menu_item(
            &format!("session-menu-pin-{id}"),
            &pin_title,
            false,
            move |s: &mut State, _tx: &mut rune::Tx| s.toggle_session_pin(&pin_id),
        ));
        let archive_id = id.clone();
        menu = menu.child(session_menu_item(
            &format!("session-menu-archive-{id}"),
            &shared_word("gui.sess.archive", "Archive"),
            false,
            move |s: &mut State, _tx: &mut rune::Tx| s.archive_session(&archive_id),
        ));
    }
    menu = menu.child(
        row()
            .w_full()
            .px(8.0)
            .py(5.0)
            .child(el().w_full().h(1.0).fill(color(RULE).alpha(0.7))),
    );
    let delete_id = id.clone();
    menu = menu.child(session_menu_item(
        &format!("session-menu-delete-{id}"),
        &shared_word("gui.sess.delete", "Delete"),
        true,
        move |s: &mut State, _tx: &mut rune::Tx| s.ask_row_delete(&delete_id),
    ));
    let mut kit = raven_kit(light);
    kit.popover_escape = true;
    rune_kit::Popover::new(format!("session-menu-popover-{id}"))
        .content_key(format!("session-menu-panel-{id}"))
        .anchor_key(format!("session-menu-{id}"))
        .open(true)
        .placement(rune_kit::Placement::BottomEnd)
        .gutter(4.0)
        .min_width(178.0)
        .max_width(300.0)
        .padding(5.0)
        .surface_fill(color(PANEL))
        .label(shared_word("gui.sess.more", "More"))
        .on_close(|s: &mut State| s.close_rail_menu())
        .child(menu)
        .build_overlay(&kit, &mut layer);
    layer
}

/// The rail's groups, in the order the page shows them: what the reader
/// pinned, what the scheduler ran, what was worked on lately, and the
/// packages read back in.
fn rail_groups(state: &State) -> El {
    let mut pinned = Vec::new();
    let mut cron = Vec::new();
    let mut recent = Vec::new();
    let mut imported = Vec::new();
    for entry in &state.sessions {
        match crate::app::rail_group_of(entry) {
            "pinned" => pinned.push(entry),
            "cron" => cron.push(entry),
            "imported" => imported.push(entry),
            _ => recent.push(entry),
        }
    }
    col()
        .key("rail-groups")
        .w_full()
        .gap(2.0)
        .child(rail_group(
            state,
            "pinned",
            &shared_word("gui.rail.pinned", "Pinned"),
            &pinned,
            None,
        ))
        .child(rail_group(
            state,
            "cron",
            &shared_word("gui.rail.from_cron", "Scheduled"),
            &cron,
            Some(caption_button(
                "rail-cron-manage",
                &shared_word("gui.rail.manage", "Manage"),
                true,
                State::open_cron,
            )),
        ))
        .child(rail_group(
            state,
            "recent",
            &shared_word("gui.rail.recent", "Recent"),
            &recent,
            None,
        ))
        .child(rail_group(
            state,
            "imported",
            &shared_word("gui.rail.imported", "Imported"),
            &imported,
            None,
        ))
}

/// One group of the rail: a heading that folds the rows away, and the rows
/// under it. A group that keeps its rows to a number folds the tail behind a
/// single row.
fn rail_group(
    state: &State,
    group: &str,
    title: &str,
    rows: &[&Session],
    action: Option<El>,
) -> El {
    let mut block = col().key(format!("rail-group-{group}")).w_full().gap(2.0);
    if rows.is_empty() {
        if !matches!(group, "cron" | "recent") {
            return block;
        }
        return block.child(rail_group_heading(state, group, title, action, true));
    }
    block = block.child(rail_group_heading(state, group, title, action, false));
    if state.rail_group_folded(group) {
        return block;
    }
    let expanded = state.rail_group_expanded(group);
    let cap = crate::app::rail_group_cap(group);
    let shown = if cap > 0 && !expanded {
        &rows[..rows.len().min(cap)]
    } else {
        rows
    };
    for entry in shown {
        block = block.child(session_row(state, entry));
    }
    if cap > 0 && rows.len() > cap {
        block = block.child(rail_group_more(group, rows.len() - cap, expanded));
    }
    block
}

/// A group heading: the name, a caret that folds the rows away, and the one
/// action the group carries.
fn rail_group_heading(
    state: &State,
    group: &str,
    title: &str,
    action: Option<El>,
    empty: bool,
) -> El {
    let folded = state.rail_group_folded(group);
    if empty {
        let mut heading = row()
            .key(format!("rail-group-{group}-fold"))
            .w_full()
            .h(28.0)
            .px(8.0)
            .gap(4.0)
            .center_y()
            .child(label(title, 12.0, 400.0, RAIL_QUIET).grow(1.0));
        if let Some(action) = action {
            heading = heading.child(action);
        }
        return heading;
    }
    let caret = rune::icon(&icons::CHEVRON_DOWN, 16.0)
        .color(color(MUTED))
        .icon_rotation(if folded {
            -std::f32::consts::FRAC_PI_2
        } else {
            0.0
        });
    let mut heading = row()
        .key(format!("rail-group-{group}-fold"))
        .role("button")
        .label(title)
        .expanded(!folded)
        .focusable(true)
        .w_full()
        .h(28.0)
        .px(8.0)
        .gap(4.0)
        .center_y()
        .radius(8.0)
        .hover_fill(color(WASH))
        .child(label(title, 12.0, 400.0, RAIL_QUIET))
        .child(caret)
        .child(el().grow(1.0));
    if let Some(action) = action {
        heading = heading.child(action);
    }
    let group = group.to_owned();
    heading.on_press(move |s: &mut State| s.toggle_rail_group(&group))
}

/// The row that opens the tail of a group that keeps its rows to a number.
fn rail_group_more(group: &str, hidden: usize, expanded: bool) -> El {
    let title = if expanded {
        shared_word("gui.rail.collapse", "Collapse")
    } else {
        shared_fill(
            "gui.rail.expand_rest",
            "Show {n} more",
            &[("n", &hidden.to_string())],
        )
    };
    let group = group.to_owned();
    caption_button(
        &format!("rail-group-more-{group}"),
        &title,
        true,
        move |s: &mut State| s.toggle_rail_group_expanded(&group),
    )
}

/// The byte ranges a term hits in a result, ignoring case.
fn search_marks(value: &str, term: &str) -> Vec<(usize, usize)> {
    let needle = term.trim().to_lowercase();
    if needle.is_empty() {
        return Vec::new();
    }
    let mut marks = Vec::new();
    let mut at = 0usize;
    while at < value.len() {
        let rest = &value[at..];
        let mut lowered = String::new();
        let mut end = at;
        for (offset, ch) in rest.char_indices() {
            lowered.extend(ch.to_lowercase());
            end = at + offset + ch.len_utf8();
            if lowered.len() >= needle.len() {
                break;
            }
        }
        if lowered.starts_with(&needle) {
            marks.push((at, end));
            at = end;
            continue;
        }
        let step = rest.chars().next().map(char::len_utf8).unwrap_or(1);
        at += step;
    }
    marks
}

fn search_spans(value: &str, term: &str) -> Vec<rune::Span> {
    let ink = color(WARM).alpha(0.30);
    search_marks(value, term)
        .into_iter()
        .map(|(start, end)| rune::Span::new(start, end).bg(ink, 1.0))
        .collect()
}

fn search_marked_text(value: &str, term: &str, size: f32, weight: f32, ink: Tone) -> El {
    let spans = search_spans(value, term);
    let mut out = text(value.to_owned())
        .font(TextStyle::new(size, weight).lh(size + 6.0))
        .color(color(ink))
        .help_when_truncated(value.to_owned());
    if !spans.is_empty() {
        out = out.spans(spans).span_radius(3.0);
    }
    out
}

/// One message a term found: who said it and what they said. The
/// conversation it belongs to is the heading above it.
fn hit_row(hit: &SearchHit, selected: bool, term: &str) -> El {
    let who = if hit.role.as_deref() == Some("user") {
        shared_word("gui.find.role_user", "You")
    } else {
        shared_word("gui.find.role_assistant", "Raven")
    };
    let found = hit.clone();
    let name = coloned(&who, &hit.text);
    let words = row()
        .w_full()
        .gap(8.0)
        .center_y()
        .child(label(who.as_str(), 11.0, 500.0, FAINT))
        .child(
            search_marked_text(hit.text.as_str(), term, 12.0, 450.0, MUTED)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    let mut row = col()
        .key(format!(
            "hit-{}-{}",
            hit.session_id,
            hit.message_index.unwrap_or_default()
        ))
        .role("option")
        .label(name)
        .checked(selected)
        .focusable(true)
        .w_full()
        .px(16.0)
        .py(10.0)
        .pl(28.0)
        .gap(2.0)
        .radius(0.0)
        .fill(if selected {
            color(WASH)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(words);
    row = row.on_press(move |s: &mut State, tx: &mut rune::Tx| {
        s.close_find();
        s.open_hit(&found, tx);
    });
    row
}

/// One conversation in the search results: its name, how many of its
/// messages matched, and the last words it carries. Clicking it opens the
/// conversation, the way the web client's does.
fn search_session_row(
    entry: &Session,
    messages: usize,
    local: bool,
    selected: bool,
    term: &str,
) -> El {
    let title = entry.label();
    let mut block = col()
        .key(format!("search-session-{}", entry.id))
        .role("option")
        .label(title.clone())
        .checked(selected)
        .focusable(true)
        .w_full()
        .px(16.0)
        .py(10.0)
        .gap(2.0)
        .radius(0.0)
        .fill(if selected {
            color(WASH)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            search_marked_text(
                &title,
                term,
                13.5,
                if selected { 500.0 } else { 450.0 },
                TEXT,
            )
            .w_full()
            .truncate(),
        );
    if local && !entry.preview.trim().is_empty() {
        block = block.child(
            search_marked_text(entry.preview.as_str(), term, 12.0, 450.0, MUTED)
                .w_full()
                .truncate(),
        );
    }
    if messages > 0 {
        let count = messages.to_string();
        let count_text = shared_fill("gui.find.hits", "{n} messages", &[("n", &count)]);
        block = block.child(label(count_text.as_str(), 11.0, 500.0, FAINT));
    }
    let opened = entry.clone();
    block.on_press(move |s: &mut State| {
        s.choose_search_session(&opened);
    })
}

/// What the search says when it found nothing.
fn search_empty_text(_state: &State) -> String {
    shared_word("gui.find.empty", "No conversation matches that.")
}

/// The line that says what the search found: how many conversations carry the
/// term and how many of their messages do.
fn search_count_text(_state: &State, matches: &[SearchMatch]) -> String {
    if _state.searching && matches.is_empty() {
        return shared_word("gui.find.searching", "Searching messages...");
    }
    let sessions = matches.len();
    let messages: usize = matches.iter().map(|entry| entry.hits.len()).sum();
    shared_fill(
        "gui.find.count_hits",
        "{sessions} conversations, {hits} messages",
        &[
            ("sessions", &sessions.to_string()),
            ("hits", &messages.to_string()),
        ],
    )
}

fn search_count(state: &State, matches: &[SearchMatch]) -> El {
    let value = search_count_text(state, matches);
    text(value.clone())
        .font(TextStyle::new(11.0, 500.0).mono().lh(16.0))
        .color(color(FAINT))
        .key("search-count")
        .px(16.0)
        .py(8.0)
}

/// The session search dialog: the card the magnifier and Cmd+K raise over
/// the window, with the field, the count and the matches beneath it.
fn search_dialog(state: &State, layout: Layout) -> El {
    let search_title = shared_word("gui.search_sessions", "Search sessions");
    let query = state.search.text.trim().to_owned();
    let matches = state.search_matches();
    let total = state.search_item_count();
    let at = if total == 0 {
        0
    } else {
        state.find_active.min(total - 1)
    };
    let mut items: Vec<El> = Vec::new();
    let mut active_key = String::new();
    let mut index = 0usize;
    for entry in &matches {
        let key = format!("search-session-{}", entry.session.id);
        if index == at {
            active_key = key;
        }
        items.push(search_session_row(
            entry.session,
            entry.hits.len(),
            entry.local,
            index == at,
            &query,
        ));
        index += 1;
        for hit in &entry.hits {
            let key = format!(
                "hit-{}-{}",
                hit.session_id,
                hit.message_index.unwrap_or_default()
            );
            if index == at {
                active_key = key;
            }
            items.push(hit_row(hit, index == at, &query));
            index += 1;
        }
    }
    let showing = !query.is_empty() && !items.is_empty();
    let mut field = text_input(&state.search, TextStyle::new(14.0, 450.0))
        .key("sfind")
        .role("combobox")
        .label(search_title.clone())
        .has_popup(rune::HasPopup::Listbox)
        .auto_complete(rune::AutoComplete::List)
        .expanded(showing)
        .grow(1.0)
        .min_w(0.0)
        .h(44.0)
        .px(0.0)
        .color(color(TEXT))
        .placeholder(search_title.clone(), color(FAINT))
        .on_edit(|s: &mut State| &mut s.search)
        .on_input_key(|s: &mut State, event: &rune::KeyEvent, tx: &mut rune::Tx| {
            s.search_key(event, tx)
        });
    if showing {
        field = field.controls("find-list");
        if !active_key.is_empty() {
            field = field.active_descendant(active_key);
        }
    }
    let clear_title = shared_word("gui.clear_search", "Clear search");
    let clear = row()
        .key("sclr")
        .role("button")
        .label(clear_title.as_str())
        .focusable(true)
        .size(24.0, 24.0)
        .center()
        .radius(4.0)
        .hover_fill(color(WASH))
        .help(clear_title)
        .child(glyph(&icons::CLOSE, 14.0, FAINT))
        .on_press(|s: &mut State, tx: &mut rune::Tx| {
            s.clear_find();
            tx.wake_after(std::time::Duration::from_millis(16));
        });
    let field_row = row()
        .key("find-field")
        .w_full()
        .h(44.0)
        .px(16.0)
        .gap(8.0)
        .center_y()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(RULE))
        .child(glyph(&icons::SEARCH, 16.0, FAINT))
        .child(field);
    let field_row = if !query.is_empty() {
        field_row.child(clear)
    } else {
        field_row
    };
    let width = (layout.width - 32.0).max(280.0).min(640.0);
    let mut card = col()
        .key("find-card")
        .role("dialog")
        .label(search_title.clone())
        .w(width)
        .max_w(width)
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .modal(true, |s: &mut State| s.close_find())
        .child(field_row);
    if !query.is_empty() {
        card = card.child(search_count(state, &matches));
        if items.is_empty() {
            if !state.searching && state.search_term_is_current() {
                let empty = search_empty_text(state);
                card = card.child(
                    col()
                        .key("search-empty")
                        .w_full()
                        .padding(24.0)
                        .items_center()
                        .child(label(empty.as_str(), 12.5, 450.0, MUTED)),
                );
            }
        } else {
            let list_h = (layout.height * 0.60).clamp(160.0, 416.0);
            let list = col()
                .key("find-list")
                .role("listbox")
                .label(search_title)
                .w_full()
                .max_h(list_h)
                .scroll(ScrollSpec::default())
                .gap(0.0)
                .children(items);
            card = card.child(list);
        }
    }
    dialog_veil("find-veil", card)
}

/// The rail's import row: one line saying what the import is doing, the
/// count on the right, a thin bar under it. The line is a status, not a
/// report: which agent, how many items, which one failed is said elsewhere.
fn import_row(state: &State) -> Option<El> {
    let entry = state.import_row()?;
    let running = matches!(entry.kind, ImportRowKind::Run | ImportRowKind::Wrap);
    let name = match entry.kind {
        ImportRowKind::Scan => shared_word("gui.importSync.scan", "Looking for data to sync"),
        ImportRowKind::Run => shared_word("gui.importSync.run", "Syncing data"),
        ImportRowKind::Paused => shared_word("gui.importSync.paused", "Sync paused"),
        ImportRowKind::Done => shared_word("gui.importSync.done", "Memory import finished"),
        ImportRowKind::Wrap => match entry.phase.as_ref().map(|phase| phase.kind.as_str()) {
            Some("profile") => shared_word("gui.importSync.profile", "Building your profile"),
            Some("skills") => shared_word("gui.importSync.skills", "Installing skills"),
            _ => shared_word("gui.importSync.run", "Syncing data"),
        },
    };
    let count = match entry.kind {
        ImportRowKind::Scan => String::new(),
        ImportRowKind::Wrap => match entry.phase.as_ref() {
            Some(phase) => format!("{}/{}", phase.current, phase.total),
            None => format!("{}%", entry.pct),
        },
        ImportRowKind::Done => {
            if entry.failed > 0 {
                let failed = entry.failed.to_string();
                shared_fill(
                    "gui.importSync.failed_n",
                    "{n} did not make it",
                    &[("n", &failed)],
                )
            } else {
                String::new()
            }
        }
        _ => match entry.source.as_ref() {
            Some(source) => format!("{}% \u{b7} {}/{}", entry.pct, source.sent, source.total),
            None => format!("{}%", entry.pct),
        },
    };
    let action = match entry.kind {
        ImportRowKind::Paused => shared_word("gui.importSync.resume", "Resume import"),
        _ => shared_word("gui.importSync.retry", "Retry what failed"),
    };
    let accent = match entry.kind {
        ImportRowKind::Paused => FAINT,
        ImportRowKind::Done if entry.failed > 0 => ERROR,
        ImportRowKind::Done => GREEN,
        _ => GOLD,
    };
    let mut led = el().size(6.0, 6.0).radius(3.0).fill(color(accent));
    let mut bar = el()
        .key("import-row-progress")
        .w_frac(entry.pct as f32 / 100.0)
        .h_full()
        .fill(color(accent));
    if motion_allowed() && (running || entry.kind == ImportRowKind::Scan) {
        led = led.looping(LoopSpec::sequence(Sequence::new(BREATHE_140).repeating()));
        if entry.kind == ImportRowKind::Scan {
            bar = bar.looping(LoopSpec::sequence(Sequence::new(BREATHE_140).repeating()));
        }
    }
    // A row that can be acted on is named by the action, the way a button is;
    // a row that cannot is named by what it says.
    let spoken = if entry.clickable {
        action.clone()
    } else if count.is_empty() {
        name.clone()
    } else {
        spaced(&name, &count)
    };
    let mut main = row()
        .key("import-row-main")
        .role("button")
        .label(spoken.as_str())
        .focusable(entry.clickable)
        .disabled(!entry.clickable)
        .grow(1.0)
        .min_w(0.0)
        .gap(8.0)
        .h(20.0)
        .radius(5.0)
        .child(led)
        .child(
            label(name.as_str(), 12.0, 450.0, MUTED)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    if !count.is_empty() {
        main = main.child(
            mono_label(
                count.as_str(),
                11.0,
                500.0,
                if entry.failed > 0 { ERROR } else { MUTED },
            )
            .key("import-row-count"),
        );
    }
    let main = if entry.clickable {
        main.on_press(State::resume_import).help(action)
    } else {
        main
    };
    let mut line = row().w_full().gap(6.0).center_y().child(main);
    if running {
        line = line.child(import_row_close(
            "import-row-stop",
            &shared_word("gui.importSync.stop", "Stop sync"),
            State::stop_import,
        ));
    } else if entry.kind == ImportRowKind::Done {
        line = line.child(import_row_close(
            "import-row-dismiss",
            &shared_word("gui.importSync.dismiss", "Dismiss"),
            State::dismiss_import,
        ));
    }

    Some(
        col()
            .key("import-row")
            .role("status")
            .px(10.0)
            .py(7.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .w_full()
            .gap(5.0)
            .child(line)
            .child(
                col()
                    .w_full()
                    .h(3.0)
                    .radius(2.0)
                    .fill(color(RULE))
                    .child(bar),
            ),
    )
}

/// The row's close mark: it stops a running import, or lets a finished one
/// go.
fn import_row_close(key: &str, title: &str, action: impl Fn(&mut State) + 'static) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let title = title.as_str();
    row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(true)
        .size(18.0, 18.0)
        .center()
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(glyph(&icons::CLOSE, 11.0, MUTED))
        .on_press(action)
}

/// The folder a conversation runs in, said once beside its title: the engine
/// cannot move a conversation once it has started, so the folder cannot change
/// any more, but which folder it is stays worth knowing. A draft has no tag;
/// its folder is chosen from the composer's "@" menu.
fn workdir_tag(state: &State) -> Option<El> {
    let session = state.selected.as_ref()?;
    let dir = session.workdir.as_deref().unwrap_or("").trim();
    let (name, title) = if dir.is_empty() {
        (
            shared_word("gui.wd.none", "Default folder"),
            shared_word("gui.wd.none_h", "Work in the default folder"),
        )
    } else {
        (workdir_base(dir).to_owned(), dir.to_owned())
    };
    let is_default = dir.is_empty();
    let spoken = crate::i18n::fill(
        "{a}: {b}",
        &[
            ("a", &shared_word("gui.wd.title", "Workspace")),
            ("b", &name),
        ],
    );
    let mut tag = row()
        .key("workdir-tag")
        .label(spoken.as_str())
        .gap(5.0)
        .center_y()
        .py(2.0)
        .pr(8.0)
        .pl(if is_default { 2.0 } else { 8.0 })
        .radius(6.0);
    if !is_default {
        tag = tag.fill(color(SURFACE));
    }
    Some(
        tag.child(glyph(
            &icons::FOLDER,
            12.0,
            if is_default { FAINT } else { MUTED },
        ))
        .child(
            label(
                name.as_str(),
                11.5,
                450.0,
                if is_default { FAINT } else { MUTED },
            )
            .truncate(),
        )
        .help(title),
    )
}

/// The last segment of a path, on either separator: the folder's own name.
fn workdir_base(path: &str) -> &str {
    let trimmed = path.trim_end_matches(['/', '\\']);
    if trimmed.is_empty() {
        return path;
    }
    trimmed
        .rsplit(['/', '\\'])
        .find(|part| !part.is_empty())
        .unwrap_or(path)
}
#[cfg(test)]
mod workdir_tests {
    use super::workdir_base;

    #[test]
    fn a_path_is_named_by_its_last_segment() {
        assert_eq!(workdir_base("/Users/liv/work"), "work");
        assert_eq!(workdir_base("/Users/liv/work/"), "work");
        assert_eq!(workdir_base("C:\\Users\\liv\\work"), "work");
        assert_eq!(workdir_base("/"), "/");
    }
}
/// Where a new conversation runs: the default, or a folder the reader has
/// worked in before.
fn new_session_menu(state: &State) -> El {
    let mut menu = col()
        .key("new-session-menu")
        .w_full()
        .padding(7.0)
        .gap(4.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label(
            shared_word("gui.at.folder", "Folder").as_str(),
            10.5,
            600.0,
            MUTED,
        ));
    let default_word = shared_word("gui.wd.none", "Default folder");
    let default = default_word.as_str();
    let default_help = shared_word("gui.wd.none_h", "Work in the default folder");
    menu = menu.child(
        row()
            .key("new-session-default")
            .role("button")
            .label(default)
            .focusable(true)
            .w_full()
            .gap(6.0)
            .h(20.0)
            .px(4.5)
            .radius(5.0)
            .hover_fill(color(WASH))
            .child(glyph(&icons::FOLDER, 11.0, MUTED))
            .child(label(default, 10.5, 600.0, MUTED))
            .on_press(|s: &mut State| s.new_session_in(None))
            .help(default_help),
    );
    if state.folder_dialog {
        // The host's own folder dialog: the only way to a folder the reader
        // has not worked in before.
        let pick_word = shared_word("gui.wd.open", "Choose a local folder...");
        menu = menu.child(
            row()
                .key("new-session-pick")
                .role("button")
                .label(pick_word.as_str())
                .focusable(true)
                .w_full()
                .gap(6.0)
                .h(20.0)
                .px(4.5)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::FOLDER, 11.0, MUTED))
                .child(label(pick_word.as_str(), 10.5, 600.0, MUTED))
                .on_press(State::pick_workdir),
        );
    }
    for dir in state.recent_workdirs() {
        let name = workdir_base(&dir).to_owned();
        let path = dir.clone();
        let taken = path.clone();
        menu = menu.child(
            row()
                .key(format!("new-session-workdir-{name}"))
                .role("button")
                .label(name.as_str())
                .focusable(true)
                .w_full()
                .gap(6.0)
                .h(20.0)
                .px(4.5)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::FOLDER, 11.0, MUTED))
                .child(label(name.as_str(), 10.5, 600.0, MUTED))
                .on_press(move |s: &mut State| s.new_session_in(Some(taken.clone())))
                .help(path),
        );
    }
    menu
}
/// The grip on the rail's edge: the reader drags it to make the rail
/// wider or narrower, the way the web client's rail is dragged.
fn rail_grip(state: &State) -> El {
    let start = state.rail_width;
    row()
        .key("rail-grip")
        .absolute(start - 4.0, 0.0)
        .w(8.0)
        .h_full()
        .justify_center()
        .hit()
        .cursor(rune::Cursor::ResizeE)
        .help(crate::i18n::localize("Drag to resize the sidebar".into()))
        .child(el().w(1.0).h_full().fill(color(RULE)))
        .on_drag(move |s: &mut State, d: &mut rune::Drag, _| {
            if d.phase == rune::Phase::Down {
                d.set_data_rect([start, 0.0, 0.0, 0.0]);
            } else {
                let start = d.data_rect()[0];
                s.resize_rail(start, d.dx);
                if d.phase == rune::Phase::Up {
                    s.finish_rail_drag();
                }
            }
        })
}

/// The notice in the rail's foot: a newer Raven is out, and the row says so
/// and offers the upgrade, the way the web client's foot does.
fn update_note(state: &State) -> Option<El> {
    #[derive(Clone, Copy)]
    enum Notice {
        Upgrade,
        Behind,
        Page,
    }
    let (text, action, notice) = if state.upgrade_known() {
        let text = match state.upgrade_latest() {
            Some(latest) => {
                let version = format!("v{latest}");
                shared_fill("gui.upg.note", "New version {v}", &[("v", &version)])
            }
            None => shared_word("gui.upg.note_bare", "New version available"),
        };
        let action = shared_word("gui.upg.go", "Upgrade");
        (text, action, Notice::Upgrade)
    } else if state.page_behind {
        (
            shared_word("gui.update.behind", "Stale page build"),
            shared_word("gui.update.behind_how", "How to rebuild"),
            Notice::Behind,
        )
    } else if state.page_ui_updated {
        (
            shared_word("gui.update.note", "UI updated on disk"),
            shared_word("gui.update.reload", "Reload"),
            Notice::Page,
        )
    } else {
        return None;
    };
    Some(
        row()
            .key("update-note")
            .role("button")
            .label(text.as_str())
            .focusable(true)
            .w_full()
            .h(32.0)
            .px(8.0)
            .gap(8.0)
            .center_y()
            .radius(8.0)
            .fill(color(WASH))
            .hover_fill(color(SELECTED))
            .child(el().size(6.0, 6.0).radius(3.0).fill(color(GOLD)))
            .child(
                label(text.as_str(), 12.5, 500.0, TEXT)
                    .grow(1.0)
                    .shrink()
                    .truncate(),
            )
            .child(label(action.as_str(), 12.5, 600.0, GOLD))
            .on_press(move |s: &mut State| match notice {
                Notice::Upgrade => s.ask_upgrade_from_rail(),
                Notice::Behind => s.explain_page_behind(),
                Notice::Page => s.reload_page(),
            }),
    )
}

fn rail_more_panel(state: &State) -> El {
    let more_title = shared_word("gui.nav.more", "More");
    col()
        .key("rail-more-panel")
        .role("dialog")
        .label(more_title)
        .w_full()
        .padding(6.0)
        .gap(2.0)
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear())
        .child(rail_row(
            "knowledge",
            &icons::KNOWLEDGE,
            &shared_word("gui.nav.knowledge", "Knowledge"),
            state.knowledge_open,
            None,
            |s| {
                s.close_rail_more();
                s.close_navigation();
                s.open_knowledge();
            },
        ))
        .child(
            rail_row(
                "import-session",
                &icons::FILE_IMPORT,
                &match &state.import_upload_name {
                    Some(name) => {
                        shared_fill("gui.nav.importing", "Importing {name}", &[("name", name)])
                    }
                    None => shared_word("gui.nav.import", "Import session"),
                },
                false,
                None,
                State::pick_imported_package,
            )
            .disabled(state.import_upload_name.is_some())
            .focusable(state.import_upload_name.is_none()),
        )
}

fn rail(state: &State, width: f32, layout: Layout, drawer: bool) -> El {
    let close_title = if drawer {
        shared_word("gui.close", "Close")
    } else {
        shared_word("gui.collapse_rail", "Collapse sidebar")
    };
    let collapse_action: fn(&mut State) = if drawer {
        State::close_navigation
    } else {
        State::collapse_rail
    };
    let collapse = if drawer {
        ghost_icon(
            "phone-nav-close",
            &icons::CLOSE,
            &close_title,
            &close_title,
            true,
            collapse_action,
        )
    } else {
        ghost_icon(
            "rail-collapse",
            &icons::RAIL_TOGGLE,
            &close_title,
            &close_title,
            true,
            collapse_action,
        )
    };
    let search_title = shared_word("gui.search_sessions", "Search sessions");
    let search = row()
        .key("rail-search")
        .role("button")
        .label(search_title.as_str())
        .focusable(true)
        .size(28.0, 28.0)
        .center()
        .radius(8.0)
        .press_scale(0.96)
        .child(glyph(&icons::SEARCH, 16.0, MUTED))
        .help(search_title.clone())
        .help_keys([rune::HelpKey::cmd(), rune::HelpKey::text("K")])
        .on_press(|s: &mut State, tx: &mut rune::Tx| s.toggle_find(tx));
    let top = row()
        .key("rail-top")
        .w_full()
        .h(64.0 + layout.safe_top)
        .pt(20.0 + layout.safe_top)
        .pb(16.0)
        .px(12.0)
        .gap(4.0)
        .center_y()
        .child(
            row()
                .key("rail-wordmark")
                .gap(6.0)
                .center_y()
                .grow(1.0)
                .child(raven_mark(24.0))
                .child(
                    text("RAVEN".to_owned())
                        .font(TextStyle::new(14.0, 600.0).lh(20.0))
                        .color(color(TEXT)),
                ),
        )
        .child(collapse)
        .child(search);

    let draft_current = state.selected.is_none() && !any_page_open(state);
    let mut nav = col()
        .key("rail-nav")
        .w_full()
        .px(8.0)
        .pt(8.0)
        .pb(4.0)
        .gap(4.0)
        .child(rail_row(
            "new-session",
            &icons::PLUS,
            &shared_word("gui.new_task", "New session"),
            draft_current,
            None,
            |s| {
                s.close_rail_more();
                s.toggle_new_session_menu();
            },
        ))
        .child(rail_row(
            "agents",
            &icons::AGENTS_GLYPH,
            &shared_word("gui.nav.hub", "Connectors"),
            state.extagents_open,
            None,
            |s| {
                s.close_rail_more();
                s.open_extagents();
            },
        ))
        .child(rail_row(
            "skills",
            &icons::TOOLS,
            &shared_word("gui.nav.skills_tools", "Skills & Tools"),
            state.skills_open,
            None,
            |s| {
                s.close_rail_more();
                s.open_skills();
            },
        ))
        .child(rail_row(
            "memory",
            &icons::MEMORY,
            &shared_word("gui.nav.mem", "Memory"),
            state.memory_open,
            None,
            |s| {
                s.close_rail_more();
                s.open_memory();
            },
        ))
        .child(rail_row(
            "tasks",
            &icons::TASKS,
            &shared_word("gui.nav.tasks_board", "Task Board"),
            state.tasks_open,
            rail_badge(state.desk_needing_you()),
            |s| {
                s.close_rail_more();
                s.open_tasks();
            },
        ));
    let more_title = shared_word("gui.nav.more", "More");
    let more_current = state.knowledge_open;
    let more_busy = state.import_upload_name.is_some();
    let mut more = row()
        .key("rail-more")
        .role("button")
        .label(more_title.as_str())
        .expanded(state.rail_more_open || more_busy)
        .has_popup(rune::HasPopup::Menu)
        .controls("rail-more-panel")
        .focusable(!more_busy)
        .disabled(more_busy)
        .busy(more_busy)
        .w_full()
        .h(32.0)
        .px(8.0)
        .gap(8.0)
        .center_y()
        .radius(8.0)
        .fill(if more_current {
            color(WASH)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(glyph(
            &icons::LAYERS,
            16.0,
            if more_current { TEXT } else { MUTED },
        ))
        .child(
            label(
                more_title.as_str(),
                14.0,
                if more_current { 500.0 } else { 400.0 },
                TEXT,
            )
            .grow(1.0)
            .shrink()
            .truncate(),
        )
        .on_press(State::toggle_rail_more);
    if more_current {
        more = more
            .current(rune::Current::True)
            .focus_ring(2.0, -2.0, color(AMBER))
            .border_sides([0.0, 0.0, 0.0, 3.0], color(FOCUS_WARM));
    }
    nav = nav.child(more);
    if state.rail_more_open || more_busy {
        nav = nav.child(rail_more_panel(state));
    }

    let short = layout.visible_height() - layout.safe_top - layout.safe_bottom < 700.0;
    let list = col()
        .key("session-list")
        .w_full()
        .grow(1.0)
        .min_h(if short { 96.0 } else { 0.0 })
        .px(8.0)
        .pb(8.0)
        .scroll(ScrollSpec::default())
        .gap(2.0)
        .child(rail_groups(state));

    let mut foot = col()
        .key("rail-foot")
        .w_full()
        .px(8.0)
        .pt(16.0)
        .pb(16.0 + layout.safe_bottom)
        .gap(2.0);
    if let Some(note) = update_note(state) {
        foot = foot.child(note);
    }
    if let Some(import) = import_row(state) {
        foot = foot.child(col().w_full().pb(6.0).child(import));
    }
    let settings_label = shared_word("gui.nav.set", "Settings");
    let settings_row = row()
        .key("settings")
        .role("button")
        .label(settings_label.as_str())
        .focusable(true)
        .w_full()
        .h(32.0)
        .px(8.0)
        .gap(8.0)
        .center_y()
        .radius(8.0)
        .hover_fill(color(WASH))
        .help(settings_label.clone())
        .help_keys([rune::HelpKey::cmd(), rune::HelpKey::text(",")])
        .child(glyph(&icons::GEAR, 16.0, TEXT))
        .child(
            label(settings_label.as_str(), 14.0, 400.0, TEXT)
                .grow(1.0)
                .shrink()
                .truncate(),
        )
        .child(
            text("\u{2318},".to_owned())
                .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
                .color(color(FAINT)),
        )
        .on_press(State::open_settings);
    foot = foot.child(settings_row);

    let mut rail = col()
        .key("session-rail")
        .role("navigation")
        .label(crate::i18n::localize("Sessions".into()))
        .w(width)
        .h_full()
        .gap(0.0)
        .fill(color(if drawer { PAPER } else { RAIL }))
        .child(top)
        .child(nav);
    if state.new_session_menu_open {
        rail = rail.child(new_session_menu(state));
    }
    rail = rail
        .child(list.scroll_bar_styled(overlay_bar()))
        .child(foot);
    if short {
        rail = rail.scroll(ScrollSpec::default());
    }
    rail
}

fn message(state: &State, position: usize) -> El {
    let entry = &state.entries[position];
    if entry.role == Role::Deliverable {
        let mut start = position;
        while start > 0 && !state.entries[start - 1].opens_turn() {
            start -= 1;
        }
        let mut end = position + 1;
        while end < state.entries.len() && !state.entries[end].opens_turn() {
            end += 1;
        }
        let group: Vec<usize> = (start..end)
            .filter(|&at| state.entries[at].role == Role::Deliverable)
            .collect();
        let anchor = group.last().copied().unwrap_or(position);
        if position != anchor {
            return el().key(format!("arts-spacer-{}", entry.id)).h(0.0);
        }
        let files: Vec<&Deliverable> = group
            .iter()
            .filter_map(|&at| state.entries[at].artifact.as_ref())
            .collect();
        if !files.is_empty() {
            return arts::deliverable_group(
                entry.id,
                &files,
                state.artifacts_open.contains(&entry.id),
            );
        }
    }
    let previous = state.entries[..position]
        .iter()
        .rev()
        .find(|entry| entry.role == Role::User && entry.when.is_some())
        .and_then(|entry| entry.when);
    entry_card(state, entry, state.live == Some(position), previous)
}

/// The toggles a row carries, and which of them the reader has opened: a
/// row that does not know is a row that does not repaint.
fn row_marks(state: &State, entry: &Entry) -> Vec<(u64, u8)> {
    let mut marks = Vec::new();
    if state.tool_open.contains(&entry.id) {
        marks.push((entry.id, 0));
    }
    if state.delivery_open.contains(&entry.id) {
        marks.push((entry.id, 1));
    }
    if state.ask_clip_open.contains(&entry.id) {
        marks.push((entry.id, 2));
    }
    if state.ask_files_open.contains(&entry.id) {
        marks.push((entry.id, 3));
    }
    marks
}

/// The pictures a row shows, and how many of them have landed: a row that
/// waits for a picture has to be drawn again when it arrives.
fn row_pictures(state: &State, entry: &Entry) -> usize {
    entry
        .tool
        .as_ref()
        .and_then(|call| call.media.as_ref())
        .map(|media| {
            media
                .images
                .iter()
                .filter(|path| state.pictures.contains_key(*path))
                .count()
        })
        .unwrap_or_default()
}

/// Open what a piece of prose points at: the file it names, when the
/// reader can open it, or the page it links to.
fn open_prose(s: &mut State, url: &str, tx: &mut rune::Tx) {
    // A reference to a note of the document being read takes the reader to
    // the note itself.
    if let Some(number) = url.strip_prefix("#fn-") {
        tx.scroll_key_to(format!("footnote-{number}"), FOOTNOTE_LEAD);
        return;
    }
    let named = crate::app::PathIndex::of(s).file(url);
    if let Some(path) = named {
        s.open_named_file(&path);
        return;
    }
    if let Some(target) = crate::app::link_target(url) {
        s.open_link_target(&target);
        return;
    }
    s.open_page(url, tx);
}

/// The chip a path in prose wears: the file or the folder it names, drawn
/// the way the web client draws a thing that is being handed over.
fn path_pill(url: &str, host_is_local: bool) -> Option<(rune::PillStyle, Option<rune::Pixels>)> {
    let target = crate::app::link_target(url)?;
    if target.dir && !host_is_local {
        return None;
    }
    let link = color(LINK);
    Some((
        rune::PillStyle::new()
            .bg(link.alpha(0.10))
            .ring(link.alpha(0.32), 1.0)
            .radius(PATH_R)
            .icon(if target.dir {
                &icons::FOLDER
            } else {
                &icons::FILE
            }),
        None,
    ))
}

/// Rewrite local link labels so the author's words and the file name both
/// show, as the web client's deliverable chip does.
fn chip_transform(host_is_local: bool) -> rune_kit::InputTransform {
    rune_kit::InputTransform::new(move |slice| crate::app::local_link_edits(slice, host_is_local))
        .key(host_is_local)
}

/// One row of the transcript. A row inside a fold is drawn by the same code
/// as a row on its own.
fn entry_card(state: &State, entry: &Entry, live: bool, previous: Option<Moment>) -> El {
    let copied = state.copied == Some(entry.id);
    let session = state.selected.as_ref().map(|entry| entry.id.clone());
    let open = state.delivery_open.contains(&entry.id);
    let clip = state.ask_clip_open.contains(&entry.id);
    let expanded = state.ask_files_open.contains(&entry.id);
    let folded = entry
        .fold
        .as_ref()
        .map(|fold| {
            // A fold holds the rows of the work behind an answer, and each of
            // them carries its own toggles: a fold that does not know they
            // were opened paints them as they were.
            let mut marks: Vec<(u64, u8)> = Vec::new();
            let mut pictures: Vec<(u64, usize)> = Vec::new();
            for step in &fold.steps {
                marks.extend(row_marks(state, step));
                pictures.push((step.id, row_pictures(state, step)));
            }
            (fold.open, fold.steps.len(), marks, pictures)
        })
        .unwrap_or((false, 0, Vec::new(), Vec::new()));
    let tool_open = state.tool_open.contains(&entry.id);
    let pictures = row_pictures(state, entry);
    let code_copied = state.code_copied_block(&entry.id.to_string());
    let now = crate::clock::now();
    let think_tick = if entry.role == Role::Thinking && entry.think_live {
        (state.clock_s - entry.think_started).max(0.0) as u64
    } else {
        0
    };
    rune::memo(
        format!(
            "entry-{}-{}",
            entry.id,
            session.as_deref().unwrap_or_default()
        ),
        (
            (entry.text.len(), light_mode()),
            live,
            (copied, code_copied),
            session.as_deref(),
            open,
            clip,
            expanded,
            folded,
            tool_open,
            pictures,
            (now.year, now.month, now.day),
            (
                previous.map(|when| (when.year, when.month, when.day, when.hour, when.minute)),
                entry.think_live,
                entry.think_ms,
                think_tick,
            ),
        ),
        || {
            if entry.role == Role::User {
                let runtime = entry.runtime.as_ref();
                let mut column = col()
                    .w_full()
                    .items_end()
                    .gap(6.0)
                    .hover_group()
                    .hover_motion_within(hover_fade(), hover_fade());
                if let Some(line) = date_line(entry.when, previous.as_ref(), &now) {
                    column = column.child(
                        col()
                            .key(format!("date-{}", entry.id))
                            .w_full()
                            .items_center()
                            .child(mono_label(&line, 11.0, 450.0, MUTED)),
                    );
                }
                let brief = runtime.is_some_and(|turn| turn.origin == "dispatch");
                // A picture is a thing to look at, so it stands above the
                // question rather than inside it.
                if !brief && let Some(photos) = ask_photos(state, entry, expanded) {
                    column = column.child(photos);
                }
                let (body, attachments) = if brief {
                    (entry.text.clone(), Vec::new())
                } else {
                    split_attachments(&entry.text)
                };
                let has_body = !body.trim().is_empty();
                let has_files = attachments.iter().any(|path| !is_image_path(path));
                if runtime.is_some() || has_body || has_files {
                    let clipped = !brief && ask_is_clipped(body.trim());
                    let auto = runtime.is_some();
                    let pad_y = if has_files {
                        12.0
                    } else {
                        (40.0 - BODY_LINE) / 2.0
                    };
                    let ink = if auto {
                        color(CHAT_INK)
                    } else {
                        color(BUBBLE_ME_FG)
                    };
                    let mut bubble = col()
                        .key(format!("bubble-{}", entry.id))
                        .max_w_frac(BUBBLE_MAX)
                        .px(12.0)
                        .py(pad_y)
                        .radius(CARD_R)
                        .gap(6.0);
                    if auto {
                        bubble = auto_bubble(bubble);
                    } else {
                        bubble = bubble.fill(color(BUBBLE_ME));
                    }
                    if let Some(turn) = runtime {
                        bubble = bubble.child(runtime_chip(state, turn));
                    }
                    if brief {
                        let kit = raven_kit(light_mode());
                        let paths = crate::app::PathIndex::of(state);
                        let code_surface = format!("brief-{}", entry.id);
                        let brief_copied = state.code_copied_block(&code_surface);
                        let host_local = state.host_is_local;
                        let markdown = Markdown::new(&entry.text)
                            .key(format!("markdown-brief-{}", entry.id))
                            .selectable(true)
                            .wrap_code(true)
                            .input_transform(chip_transform(host_local))
                            .code_link(color(LINK), move |code: &str| paths.target(code))
                            .code_frame(code_copy_frame(code_surface.clone(), brief_copied))
                            .code_frame_key((light_mode(), code_surface, brief_copied))
                            .link_pill(move |url| path_pill(url, host_local))
                            .link_pill_key((light_mode(), host_local))
                            .link_targets(move |url| crate::app::link_visible(url, host_local))
                            .link_help(crate::app::link_help)
                            .link_help_key(())
                            .on_link_tx(|s: &mut State, url: &str, tx: &mut rune::Tx| {
                                open_prose(s, url, tx)
                            })
                            .render(&prose(&kit));
                        bubble = bubble.child(markdown);
                    } else if has_body || has_files {
                        bubble = bubble.child(user_content(entry, clipped && !clip, expanded, ink));
                    }
                    column = column.child(bubble);
                    if clipped {
                        column = column.child(ask_clip_button(entry.id, clip));
                    }
                }
                column.child(ask_foot(entry, copied, &now).group_opacity(0.0, 1.0))
            } else if entry.role == Role::Thinking {
                thinking_entry_card(state, entry)
            } else if entry.role == Role::Tool {
                tool_entry_card(state, entry, copied)
            } else if entry.role == Role::Deliverable {
                let files: Vec<&Deliverable> = entry.artifact.iter().collect();
                arts::deliverable_group(entry.id, &files, false)
            } else if entry.role == Role::Delivered {
                delivered_entry_card(entry, open)
            } else if entry.role == Role::Notice {
                notice_entry_card(state, entry)
            } else if entry.role == Role::Fold {
                fold_entry_card(state, entry)
            } else {
                let kit = raven_kit(light_mode());
                let answer_id = entry.id;
                let paths = crate::app::PathIndex::of(state);
                let code_surface = answer_id.to_string();
                let host_local = state.host_is_local;
                let card = col()
                    .w_full()
                    .padding(16.0)
                    .gap(12.0)
                    .radius(CARD_R)
                    .fill(color(CARD_GLASS))
                    .box_shadow(glass_edge())
                    .box_shadow(glass_rim())
                    .box_shadow(glass_shadow());
                let card = card.child(
                    Markdown::new(&entry.text)
                        .key(format!("markdown-{}", entry.id))
                        .streaming(live)
                        .selectable(true)
                        .wrap_code(true)
                        .input_transform(chip_transform(host_local))
                        .code_link(color(LINK), move |code: &str| paths.target(code))
                        .code_frame(code_copy_frame(code_surface.clone(), code_copied))
                        .code_frame_key((light_mode(), code_surface, code_copied))
                        .link_pill(move |url| path_pill(url, host_local))
                        .link_pill_key((light_mode(), host_local))
                        .link_targets(move |url| crate::app::link_visible(url, host_local))
                        .link_help(crate::app::link_help)
                        .link_help_key(())
                        .on_link_tx(|s: &mut State, url: &str, tx: &mut rune::Tx| {
                            open_prose(s, url, tx)
                        })
                        .render(&prose(&kit)),
                );
                col()
                    .w_full()
                    .gap(6.0)
                    .hover_group()
                    .hover_motion_within(hover_fade(), hover_fade())
                    .child(card)
                    .child(
                        reply_foot(
                            entry,
                            copied,
                            session.clone(),
                            !state.reads_imported(),
                            &now,
                        )
                        .group_opacity(0.0, 1.0),
                    )
                    .on_secondary_press(
                        move |s: &mut State, point: rune::PointerPress, _tx: &mut rune::Tx| {
                            s.open_ctx_menu(answer_id, point.x, point.y);
                        },
                    )
            }
        },
    )
}

/// The row a turn's work folds behind: what the turn did, and the trail
/// it left behind.
fn fold_entry_card(state: &State, entry: &Entry) -> El {
    let Some(fold) = entry.fold.as_ref() else {
        return col();
    };
    let open = fold.open;
    let id = entry.id;
    let head = row()
        .key(format!("fold-{id}"))
        .role("button")
        .label(crate::i18n::localize(
            "Show the work behind this answer".into(),
        ))
        .focusable(true)
        .h(22.0)
        .px(7.0)
        .gap(6.0)
        .radius(6.0)
        .hover_fill(color(WASH))
        .child(glyph(&icons::CHEVRON_DOWN, 12.0, MUTED))
        .child(label("Done", 12.0, 550.0, MUTED));
    let failed = fold
        .steps
        .iter()
        .filter(|step| step.tool.as_ref().is_some_and(|call| !call.ok))
        .count();
    let head = if failed > 0 {
        head.child(
            row()
                .key(format!("fold-failed-{id}"))
                .h(18.0)
                .px(6.0)
                .center()
                .radius(9.0)
                .fill(color(ERROR).alpha(0.10))
                .child(label(
                    shared_fill("gui.n_failed", "{n} failed", &[("n", &failed.to_string())])
                        .as_str(),
                    10.5,
                    600.0,
                    ERROR,
                )),
        )
    } else {
        head
    }
    .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
        s.toggle_fold(id);
    });
    let mut card = col().w_full().gap(8.0).child(head);
    if open {
        let mut body = col().w_full().gap(9.0).pl(16.0);
        for step in &fold.steps {
            body = body.child(entry_card(state, step, false, None));
        }
        card = card.child(body);
    }
    card
}

/// The line under a reply: the buttons that copy it and branch the
/// conversation from it, and the moment it landed, the way the React
/// transcript carries all three under its foot.
fn reply_foot(
    entry: &Entry,
    copied: bool,
    session: Option<String>,
    branchable: bool,
    now: &crate::clock::Moment,
) -> El {
    let id = entry.id;
    let mut acts = row().center_y().gap(1.0).child(answer_copy_button(
        id,
        "reply-copy",
        entry.text.clone(),
        copied,
    ));
    if session.is_some() && branchable {
        let title = shared_word("gui.answer.branch", "Branch into a new session");
        acts = acts.child(
            row()
                .key(format!("reply-branch-{id}"))
                .role("button")
                .label(title.as_str())
                .help(title)
                .focusable(true)
                .hover_group()
                .hover_motion_within(hover_fade(), hover_fade())
                .size(27.0, 27.0)
                .center()
                .radius(7.0)
                .hover_fill(color(SURFACE))
                .child(glyph(&icons::BRANCH, 15.0, FAINT).group_color(color(CHAT_INK)))
                .on_press(|s: &mut State, _tx: &mut rune::Tx| {
                    s.branch_session();
                }),
        );
    }
    let mut foot = row().center_y().gap(8.0).offset(-5.0, 0.0).child(acts);
    if let Some(when) = entry.when {
        foot = foot.child(mono_label(
            crate::clock::stamp(&when, now).as_str(),
            10.5,
            450.0,
            FAINT,
        ));
    }
    foot
}

/// The line between two questions that are far apart: when the reader came
/// back. The React transcript writes the day in words while it is still one of
/// the last two, the date after that, and the clock either way.
fn date_line(when: Option<Moment>, previous: Option<&Moment>, now: &Moment) -> Option<String> {
    let when = when?;
    let earlier = previous?;
    if when.minutes_since(earlier) < DATE_GAP_MINUTES {
        return None;
    }
    let clock = format!("{:02}:{:02}", when.hour, when.minute);
    let days = now.days_since(&when);
    if days == 0 {
        Some(shared_fill(
            "gui.transcript.date_today",
            "Today {t}",
            &[("t", &clock)],
        ))
    } else if days == 1 {
        Some(shared_fill(
            "gui.transcript.date_yesterday",
            "Yesterday {t}",
            &[("t", &clock)],
        ))
    } else {
        Some(crate::clock::stamp(&when, now))
    }
}

/// The line under a question: when it was asked, and the button that copies
/// it, the way the React transcript carries them under the reader's own
/// words.
fn ask_foot(entry: &Entry, copied: bool, now: &crate::clock::Moment) -> El {
    let body = split_attachments(&entry.text).0;
    let mut foot = row().center_y().gap(8.0).offset(5.0, 0.0);
    if let Some(when) = entry.when {
        foot = foot.child(mono_label(
            crate::clock::stamp(&when, now).as_str(),
            10.5,
            450.0,
            FAINT,
        ));
    }
    if !body.trim().is_empty() {
        foot = foot.child(answer_copy_button(entry.id, "ask-copy", body, copied));
    }
    foot
}

/// The icon-only copy button of a message foot: its verb lives in the hover
/// pill, and the pill flashes Copied for a moment after the press.
fn answer_copy_button(id: u64, prefix: &str, text: String, copied: bool) -> El {
    let copy_word = shared_word("gui.answer.copy", "Copy");
    let copied_word = shared_word("gui.answer.copied", "Copied");
    let tip = if copied {
        copied_word.clone()
    } else {
        copy_word.clone()
    };
    row()
        .key(format!("{prefix}-{id}"))
        .role("button")
        .label(copy_word)
        .help(tip)
        .focusable(true)
        .hover_group()
        .hover_motion_within(hover_fade(), hover_fade())
        .size(27.0, 27.0)
        .center()
        .radius(7.0)
        .hover_fill(color(SURFACE))
        .child(glyph(&icons::ANSWER_COPY, 15.0, FAINT).group_color(color(CHAT_INK)))
        .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
            let text = text.clone();
            tx.copy_then(
                text,
                move |s: &mut State, res: Result<(), rune::CopyError>, tx: &mut rune::Tx| {
                    if res.is_ok() {
                        s.copied = Some(id);
                        s.copied_at = Some(s.clock_s);
                        tx.wake_after_key(
                            rune::WakeKey::new(1),
                            std::time::Duration::from_millis(1500),
                        );
                    }
                },
            );
        })
}

/// Gives every fenced block its own copy button, the way the web client's
/// code cards carry one; a fence that names its language gets the header
/// strip and the `< LANG >` caption, a bare fence keeps the button floating
/// over its top corner. `surface` names the prose on screen, so only the
/// block copied on it shows the tick.
fn code_copy_frame(
    surface: String,
    copied: Option<usize>,
) -> impl Fn(El, &CodeFrame<'_>) -> El + 'static {
    move |card, frame| {
        let index = frame.index;
        let is_copied = copied == Some(index);
        let copy_word = shared_word("gui.code.copy", "Copy");
        let copied_word = shared_word("gui.code.copied", "Copied");
        let surface_for_button = surface.clone();
        let make_button = move || {
            let tip = if is_copied {
                copied_word.clone()
            } else {
                copy_word.clone()
            };
            let source = frame.source.to_owned();
            let press_surface = surface_for_button.clone();
            let mut button = row()
                .key(format!("code-copy-{surface_for_button}-{index}"))
                .role("button")
                .label(copy_word.clone())
                .help(tip)
                .focusable(true)
                .hover_group()
                .hover_motion_within(hover_fade(), hover_fade())
                .size(26.0, 26.0)
                .center()
                .radius(7.0);
            if !is_copied {
                button = button.hover_fill(color(INK).alpha(0.55));
            }
            let icon = if is_copied {
                &icons::CODE_TICK
            } else {
                &icons::ANSWER_COPY
            };
            let mut mark =
                rune::icon(icon, 13.0).color(if is_copied { color(MOSS) } else { color(FAINT) });
            if !is_copied {
                mark = mark.group_color(color(CHAT_INK));
            }
            button
                .child(mark)
                .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
                    let surface = press_surface.clone();
                    tx.copy_then(
                        source.clone(),
                        move |s: &mut State,
                              res: Result<(), rune::CopyError>,
                              tx: &mut rune::Tx| {
                            if res.is_ok() {
                                s.code_copied = Some((surface.clone(), index));
                                s.code_copied_at = Some(s.clock_s);
                                tx.wake_after_key(
                                    rune::WakeKey::new(1),
                                    std::time::Duration::from_millis(1500),
                                );
                            }
                        },
                    );
                })
        };
        match frame
            .language
            .map(str::trim)
            .filter(|language| !language.is_empty())
        {
            Some(language) => {
                let header = row()
                    .key(format!("code-head-{index}"))
                    .w_full()
                    .h(40.0)
                    .center_y()
                    .pl(16.0)
                    .pr(7.0)
                    .fill(color(CHAT_HEAD))
                    .border_sides([0.5, 0.5, 0.0, 0.5], color(CHAT_RULE))
                    .corners([12.0, 12.0, 0.0, 0.0])
                    .child(
                        text(format!("< {} >", language.to_uppercase()))
                            .font(TextStyle::new(13.0, 500.0).mono().lh(26.0))
                            .color(color(CHAT_FILE_INK)),
                    )
                    .child(el().grow(1.0))
                    .child(make_button());
                col()
                    .key(format!("code-block-{index}"))
                    .w_full()
                    .child(header)
                    .child(card.corners([0.0, 0.0, 12.0, 12.0]))
            }
            None => col()
                .key(format!("code-block-{index}"))
                .w_full()
                .child(card)
                .child(make_button().pin(None, Some(6.0), Some(6.0), None)),
        }
    }
}

/// How much of the transcript must lie below the reader before the way
/// back to the newest message is offered.
const JUMP_TAIL_GAP: f32 = 24.0;

fn transcript(state: &State, layout: Layout) -> El {
    let mut viewport = col()
        .key("conversation")
        .role("log")
        .label(crate::i18n::localize("Conversation".into()))
        .grow(1.0)
        .min_h(0.0)
        .min_w(0.0)
        .items_center()
        .scroll(ScrollSpec { stick_bottom: true })
        .on_scroll_tail_gap_if(JUMP_TAIL_GAP, |s: &mut State, far| {
            s.set_away_from_tail(far)
        });
    if !state.entries.is_empty() {
        viewport = viewport.child(
            col()
                .key("messages")
                .w_full()
                .max_w(COLUMN_OUTER)
                .px(GUTTER)
                .pt(layout.topbar() + 26.0)
                .pb(12.0)
                .gap(12.0)
                .growth(GrowthSpec::default())
                .virtual_rows(
                    state.entries.len(),
                    86.0,
                    |s: &State, i| Cow::Owned(s.entries[i].id.to_string()),
                    message,
                )
                .virtual_rows_version((state.revision, light_mode()))
                .on_visible_rows(|s: &mut State, range: std::ops::Range<usize>| {
                    if s.entry_window == range {
                        return false;
                    }
                    // Bookkeeping only: the turn nav reads live layout, and committing the whole
                    // transcript for every scroll frame kept the scroller off its fast path.
                    s.entry_window = range;
                    false
                }),
        );
    } else if state.reads_imported() {
        let note = shared_word(
            "gui.sess.imported_no_transcript",
            "This package carries no session record; open the trajectory view to see what it holds",
        );
        viewport = viewport.child(
            col()
                .key("imported-note")
                .w_full()
                .max_w(COLUMN_OUTER)
                .px(GUTTER)
                .pt(layout.topbar() + 26.0)
                .items_center()
                .child(label(note.as_str(), 12.0, 450.0, MUTED).wrap_anywhere()),
        );
    }
    page_scroll(viewport, "conversation")
}

/// The notice that stands over the conversation while the memory backend
/// cannot write: the fault the web client says over its transcript, in the
/// place it says it.
fn memory_banner(state: &State) -> El {
    let title = crate::i18n::localize(crate::app::MEMORY_FAULT.into());
    let reason = state.memory_fault.clone().unwrap_or_default();
    let mut banner = col()
        .key("memory-banner")
        .role("status")
        .label(title.as_str())
        .w(560.0)
        .px(12.0)
        .py(9.0)
        .gap(3.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0, 1.0, 1.0, 2.0], color(ERROR))
        .child(label(title.as_str(), 12.5, 600.0, ERROR));
    if !reason.is_empty() && reason != crate::app::MEMORY_FAULT {
        banner = banner.child(label(reason.as_str(), 12.0, 500.0, MUTED).wrap_anywhere());
    }
    // The way back to the newest message stands over the transcript too, so
    // the notice lifts above it rather than under it.
    let gap = if state.away_from_tail { 52.0 } else { 8.0 };
    // The cards that wait for the reader stand above the composer panel, so
    // the notice stands over the whole of it rather than over their buttons.
    banner.anchored("composer-area", rune::Side::Top, rune::Align::Center, gap)
}

/// The way back to the newest message: the round button the web client's
/// pill is, hung over the transcript while the reader stands away from its
/// end.
fn jump_pill() -> El {
    let name = shared_word("gui.pill.bottom", "Back to bottom");
    col()
        .key("jump-to-latest")
        .role("button")
        .label(name.clone())
        .focusable(true)
        .size(32.0, 32.0)
        .radius(16.0)
        .center()
        .fill(color(PANEL))
        .hover_fill(color(WASH))
        .press_fill(color(SELECTED))
        .border_sides([1.0; 4], color(RULE))
        .cursor(rune::Cursor::Pointer)
        .help(name)
        .child(glyph(&icons::ARROW_DOWN, 15.0, MUTED))
        .on_press(|s: &mut State, tx: &mut rune::Tx| s.jump_to_latest(tx))
        .anchored("composer-panel", rune::Side::Top, rune::Align::Center, 12.0)
}

/// The question above the content at the transcript's top edge: the last turn
/// whose question starts above that edge, which is where the way back up
/// lands.
fn question_above(state: &State, cx: &Cx<State>) -> Option<u64> {
    let marks = turn_marks(&state.entries);
    let top = cx.window_layout("conversation").map(|rect| rect[1]);
    marks
        .iter()
        .rev()
        .find(|(index, entry)| {
            let key = entry.id.to_string();
            match top {
                Some(top) => cx
                    .window_layout_with(&key, move |rect| rect[1] < top)
                    .unwrap_or(*index < state.entry_window.start),
                None => *index < state.entry_window.start,
            }
        })
        .map(|(_, entry)| entry.id)
}

/// Whether the way back up is offered: while the reader is reading back
/// through the history, the question above the content at the top edge is
/// the one they are likely to want next.
fn up_pill_offered(state: &State) -> bool {
    state.away_from_tail
}

/// The way back up: the question above the content at the transcript's top
/// edge, offered as the round button the web client's pill is.
fn up_pill(state: &State, cx: &Cx<State>) -> Option<El> {
    if !up_pill_offered(state) {
        return None;
    }
    let id = question_above(state, cx)?;
    let name = crate::i18n::localize("Previous user message".into());
    let key = id.to_string();
    Some(
        col()
            .key("jump-to-previous")
            .role("button")
            .label(name.clone())
            .focusable(true)
            .size(32.0, 32.0)
            .radius(16.0)
            .center()
            .fill(color(PANEL))
            .hover_fill(color(WASH))
            .press_fill(color(SELECTED))
            .border_sides([1.0; 4], color(RULE))
            .cursor(rune::Cursor::Pointer)
            .help(name)
            .child(glyph(&icons::ARROW_UP, 15.0, MUTED))
            .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
                tx.release_stick_bottom("conversation");
                tx.scroll_key_to(key.clone(), TURN_NAV_LEAD);
            })
            .anchored("chat-header", rune::Side::Bottom, rune::Align::Center, 12.0),
    )
}

/// The words the failure bar says: the gateway's own word for the
/// fault, in the reader's language where the catalogue holds it.
fn failure_words(state: &State) -> Option<String> {
    state
        .failure_bar
        .as_ref()
        .map(|message| crate::i18n::localize(message.clone()))
}

/// The failure that stands over the whole window: the bar the web client
/// paints across the top of the page when the gateway has gone.
fn failure_bar(state: &State) -> Option<El> {
    let line = failure_words(state)?;
    Some(
        el().key("failure-bar")
            .role("status")
            .label(line.as_str())
            .absolute(0.0, 0.0)
            .w_full()
            .px(16.0)
            .py(10.0)
            .center()
            .fill(color(CLAY))
            .child(
                text(line.as_str())
                    .font(TextStyle::new(13.0, 500.0).mono().lh(20.8))
                    .color(color(INK_ON_ACCENT))
                    .wrap_anywhere(),
            ),
    )
}

/// The shade over the window while an upgrade runs: the page dims and the
/// card stands in the middle of it, the way the web client's does.
fn upgrade_shade(state: &State, width: f32) -> Option<El> {
    let card = state.upgrade_card.as_ref()?;
    let shade = el()
        .key("upgrade-shade")
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .fill(color(Tone::rgba(0xffffff, 0.72, 0x1a1713, 0.72)));
    let shade = if motion_allowed() {
        shade.backdrop_blur(3.0)
    } else {
        shade
    };
    Some(
        shade
            .center()
            .modal_trap()
            .child(upgrade_card(state, card, width)),
    )
}

/// The progress bar: a measured fill while the helper reports bytes, the
/// sweeping segment while it cannot, and the calm strip under reduced motion.
fn upgrade_bar(progress: Option<f32>, bar_width: f32) -> El {
    let track = el()
        .key("upgrade-bar")
        .w_full()
        .h(2.0)
        .radius(2.0)
        .fill(color(PANEL))
        .clip_rounded(2.0);
    let fill = match progress {
        Some(fraction) => {
            let target = bar_width * fraction.clamp(0.0, 1.0);
            let fill = el()
                .key("upgrade-bar-fill")
                .h_full()
                .radius(2.0)
                .fill(color(GOLD));
            if motion_allowed() {
                fill.w(target)
                    .animated_width(target, Curve::tween(0.4, Easing::EASE_OUT))
            } else {
                fill.w(target)
            }
        }
        None if motion_allowed() => el()
            .key("upgrade-bar-fill")
            .h_full()
            .w_frac(0.34)
            .radius(2.0)
            .fill(color(GOLD))
            .looping(LoopSpec::slide(1.1, [-1.1, 0.0], [4.0, 0.0])),
        None => el()
            .key("upgrade-bar-fill")
            .h_full()
            .w_full()
            .radius(2.0)
            .fill(color(GOLD))
            .opacity(0.45),
    };
    track.child(fill)
}

/// The card the upgrade stands over the window with: what it says, the bar
/// that shows the install running, and the command the reader can run by
/// hand when the upgrade was refused.
fn upgrade_card(state: &State, card: &UpgradeCard, width: f32) -> El {
    let _ = state;
    let card_width = (width - 48.0).max(0.0).min(420.0);
    let mut body = col()
        .key("upgrade-card")
        .w(card_width)
        .py(18.0)
        .px(20.0)
        .radius(14.0)
        .fill(color(BASE))
        .box_shadow(popover_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE));
    let heading = |value: String| {
        text(value)
            .key("upgrade-text")
            .font(TextStyle::new(14.0, 400.0).lh(20.0))
            .color(color(TEXT))
            .wrap_anywhere()
            .mt(14.0)
    };
    if let Some(failure) = &card.failure {
        body = body.child(heading(card.text.clone()));
        let mut detail = failure.detail.clone();
        if failure.command.is_some() {
            let manual = shared_word("gui.upg.manual", "Run this in a terminal instead:");
            if detail.is_empty() {
                detail = manual;
            } else {
                detail.push('\n');
                detail.push_str(&manual);
            }
        }
        if !detail.is_empty() {
            let mut sub = col().key("upgrade-sub").w_full().mt(8.0).gap(0.0);
            for line in detail.split('\n') {
                sub = sub.child(
                    text(line.to_owned())
                        .font(TextStyle::new(12.5, 400.0).lh(20.0))
                        .color(color(MUTED))
                        .wrap_anywhere(),
                );
            }
            body = body.child(sub);
        }
        if let Some(command) = &failure.command {
            let mut code = col().grow(1.0).min_w(0.0).gap(0.0);
            for line in command.split('\n') {
                code = code.child(
                    text(line.to_owned())
                        .font(TextStyle::new(11.5, 400.0).mono().lh(17.0))
                        .color(color(TEXT))
                        .truncate(),
                );
            }
            body = body.child(
                row()
                    .key("upgrade-cmd")
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .px(10.0)
                    .py(7.0)
                    .mt(10.0)
                    .radius(8.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(code)
                    .child(upgrade_copy_button(command.clone())),
            );
        }
        let close = shared_word("gui.upg.close", "Close");
        return body.child(
            row().w_full().justify_end().mt(14.0).child(
                row()
                    .key("upgrade-close")
                    .role("button")
                    .label(close.clone())
                    .focusable(true)
                    .h(34.0)
                    .px(15.0)
                    .center()
                    .radius(7.0)
                    .border_sides([1.0; 4], color(RULE))
                    .hover_border(color(FAINT))
                    .press_scale(0.97)
                    .child(
                        text(close)
                            .font(TextStyle::new(13.0, 400.0).lh(19.0))
                            .color(color(TEXT)),
                    )
                    .on_press(State::close_upgrade_card),
            ),
        );
    }
    let bar_width = (card_width - 42.0).max(0.0);
    body = body.child(upgrade_bar(card.progress, bar_width));
    body.child(heading(card.text.clone()))
}

/// The card's copy button: the command the reader can run by hand.
fn upgrade_copy_button(command: String) -> El {
    let title = shared_word("gui.dtl.copy", "Copy");
    row()
        .key("upgrade-copy")
        .role("button")
        .label(title.clone())
        .focusable(true)
        .child(
            text(title)
                .font(TextStyle::new(11.5, 400.0).mono().lh(17.0))
                .color(color(FAINT)),
        )
        .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
            tx.copy(command.clone());
        })
}

/// The reading line, as a share of the transcript's height: the last
/// question at or above it is the turn being read.
const TURN_NAV_READ_LINE: f32 = 0.35;
/// How far under the transcript's top a mark lands the question it names.
const TURN_NAV_LEAD: f32 = crate::app::JUMP_LEAD;
/// How much of a question a mark's accessible name carries.
const TURN_NAV_NAME_MAX: usize = 200;

/// The entries that opened a turn, in the order the transcript holds them:
/// the questions the nav's marks stand for. A bubble typed into a turn
/// already under way opens no turn and gets no mark.
fn turn_marks(entries: &[Entry]) -> Vec<(usize, &Entry)> {
    entries
        .iter()
        .enumerate()
        .filter(|(_, entry)| entry.opens_turn())
        .collect()
}

/// What a turn was about, on one line: the question; for a turn nobody
/// typed, what set it off; for a question that was only files, their names.
fn turn_nav_said(entry: &Entry) -> String {
    let (body, attachments) = split_attachments(&entry.text);
    let said = body.split_whitespace().collect::<Vec<_>>().join(" ");
    if !said.is_empty() {
        return said;
    }
    if let Some(turn) = entry.runtime.as_ref() {
        return crate::i18n::localize(runtime_origin_title(&turn.origin).to_owned());
    }
    if let Some(delivery) = entry.delivery.as_ref()
        && !delivery.label.trim().is_empty()
    {
        return delivery
            .label
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
    }
    attachments
        .iter()
        .filter_map(|path| path.rsplit(['/', '\\']).next())
        .filter(|name| !name.is_empty())
        .collect::<Vec<_>>()
        .join(", ")
}

/// How long ago a question was asked, in the largest unit that is not zero.
fn turn_nav_ago(when: &Moment, now: &Moment) -> String {
    let minutes = now.minutes_since(when);
    if minutes < 1 {
        return shared_word("gui.time.ago_now", "just now");
    }
    if minutes < 60 {
        return shared_fill("gui.time.ago_m", "{n}m ago", &[("n", &minutes.to_string())]);
    }
    let hours = minutes / 60;
    if hours < 24 {
        return shared_fill("gui.time.ago_h", "{n}h ago", &[("n", &hours.to_string())]);
    }
    shared_fill(
        "gui.time.ago_d",
        "{n}d ago",
        &[("n", &(hours / 24).to_string())],
    )
}

/// Which turn is being read: the last whose question sits at or above the
/// reading line, the first while none is, and the last once the reader is at
/// the bottom, where a short final turn may never reach the line.
fn reading_turn(above: &[bool], at_end: bool) -> Option<usize> {
    if above.is_empty() {
        return None;
    }
    if at_end {
        return Some(above.len() - 1);
    }
    let mut at = 0;
    for (index, is_above) in above.iter().enumerate() {
        if *is_above {
            at = index;
        }
    }
    Some(at)
}

/// The strip of marks beside the transcript, one per turn: where the reader
/// is in a long conversation, and the way to any turn. A mark is the turn's
/// opening question and nothing else. Pointing at one raises a card with
/// the turn's number, how long ago it was asked and what was asked; a press
/// brings the question to the top of the transcript.
fn turn_nav(state: &State, cx: &mut Cx<State>) -> El {
    let marks = turn_marks(&state.entries);
    if marks.len() < 2 {
        return el();
    }
    let view = cx.window_layout("conversation");
    let line = view.map(|rect| rect[1] + rect[3] * TURN_NAV_READ_LINE);
    let above: Vec<bool> = marks
        .iter()
        .map(|(index, entry)| {
            let key = entry.id.to_string();
            match line {
                Some(line) => match cx.window_layout_with(&key, move |rect| rect[1] <= line) {
                    Some(above) => above,
                    None => *index < state.entry_window.start,
                },
                None => *index < state.entry_window.start,
            }
        })
        .collect();
    let at_end = match (view, state.entries.last()) {
        (Some(rect), Some(last)) => {
            let key = last.id.to_string();
            cx.window_layout_with(&key, move |row| row[1] + row[3] <= rect[1] + rect[3] + 1.0)
                .unwrap_or(false)
        }
        _ => false,
    };
    let reading = reading_turn(&above, at_end);
    let mut list = col().key("turn-nav-list").gap(0.0).items_end();
    if let Some(rect) = view {
        list = list
            .max_h((rect[3] - 24.0).max(0.0))
            .scroll(ScrollSpec::default());
    }
    for (turn_index, (_, entry)) in marks.iter().enumerate() {
        let id = entry.id;
        let reading_here = reading == Some(turn_index);
        let hovered = state.turn_nav_hover == Some(id);
        let bar_w = if reading_here || hovered { 16.0 } else { 8.0 };
        let bar_ink = if reading_here {
            color(FOCUS_WARM)
        } else {
            color(FAINT)
        };
        let fade = Curve::tween(if motion_allowed() { 0.15 } else { 0.0 }, Easing::EASE);
        let turn_name = crate::i18n::fill("Turn {n}", &[("n", &(turn_index + 1).to_string())]);
        let mut said = turn_nav_said(entry);
        if said.chars().count() > TURN_NAV_NAME_MAX {
            said = said.chars().take(TURN_NAV_NAME_MAX).collect::<String>() + "...";
        }
        let aria = coloned(&turn_name, &said);
        let entry_key = entry.id.to_string();
        let mut mark = row()
            .key(format!("turn-nav-mark-{id}"))
            .role("button")
            .label(aria)
            .focusable(true);
        if reading_here {
            mark = mark.current(rune::Current::True);
        }
        list = list.child(
            mark.w(22.0)
                .h(10.0)
                .justify_end()
                .center_y()
                .hover_group()
                .cursor(rune::Cursor::Pointer)
                .child({
                    let mut bar = el()
                        .key(format!("turn-nav-bar-{id}"))
                        .w(bar_w)
                        .h(2.0)
                        .radius(1.0)
                        .fill(bar_ink)
                        .frame_motion(fade);
                    if !reading_here {
                        bar = bar
                            .group_fill(color(MUTED))
                            .group_opacity(0.4, 1.0)
                            .group_motion(fade, fade);
                    }
                    bar
                })
                .on_hover_change(move |s: &mut State, over, tx: &mut rune::Tx| {
                    let before = s.turn_nav_hover;
                    s.set_turn_nav_hover(id, over);
                    if s.turn_nav_hover != before && motion_allowed() {
                        tx.animated();
                    }
                })
                .on_focus_change(move |s: &mut State, focused, tx: &mut rune::Tx| {
                    let before = s.turn_nav_hover;
                    s.set_turn_nav_hover(id, focused);
                    if s.turn_nav_hover != before && motion_allowed() {
                        tx.animated();
                    }
                })
                .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
                    tx.release_stick_bottom("conversation");
                    tx.scroll_key_to(entry_key.clone(), TURN_NAV_LEAD);
                }),
        );
    }
    col()
        .key("turn-nav")
        .role("navigation")
        .label(crate::i18n::tr("Turns"))
        .pin(None, Some(TOPBAR_HEIGHT), Some(0.0), Some(0.0))
        .w(22.0)
        .py(12.0)
        .items_end()
        .justify_center()
        .child(list)
}

/// The card a mark raises: the turn's number, how long ago it was asked,
/// and what was asked, hung to the left of the mark it belongs to.
fn turn_nav_tip_layer(state: &State, light: bool) -> Vec<El> {
    let mut layer = Vec::new();
    let Some(id) = state.turn_nav_hover else {
        return layer;
    };
    let marks = turn_marks(&state.entries);
    if marks.len() < 2 {
        return layer;
    }
    let Some(index) = marks.iter().position(|(_, entry)| entry.id == id) else {
        return layer;
    };
    let (_, entry) = marks[index];
    let label = crate::i18n::fill("Turn {n}", &[("n", &(index + 1).to_string())]);
    let now = crate::clock::now();
    let when = match entry.when {
        Some(when) => dotted(&label, &turn_nav_ago(&when, &now)),
        None => label.clone(),
    };
    let tip = col()
        .key("turn-nav-tip")
        .gap(3.0)
        .max_w(280.0)
        .px(12.0)
        .py(9.0)
        .child(
            text(when)
                .font(TextStyle::new(11.0, 500.0).mono().lh(16.0))
                .color(color(MUTED)),
        )
        .child(
            text(turn_nav_said(entry))
                .font(TextStyle::new(13.0, 450.0).lh(19.0))
                .color(color(TEXT))
                .wrap_anywhere()
                .max_lines(3),
        );
    let mut kit = raven_kit(light);
    kit.popover_escape = true;
    rune_kit::Popover::new("turn-nav-tip")
        .anchor_key(format!("turn-nav-mark-{id}"))
        .open(true)
        .placement(rune_kit::Placement::Left)
        .gutter(6.0)
        .min_width(0.0)
        .max_width(280.0)
        .padding(0.0)
        .surface_fill(color(BASE))
        .label(label)
        .non_blocking_dismiss(true)
        .on_close(move |s: &mut State| s.set_turn_nav_hover(id, false))
        .child(tip)
        .build_overlay(&kit, &mut layer);
    layer
}

/// What the reader is judging, laid out by the kind of the request: the web
/// client's gate draws the evidence as the kind reads it, not as the raw
/// account the engine sent.
fn gate_evidence(kind: &str, evidence: &serde_json::Value, command: &str) -> Option<El> {
    let mut parts: Vec<El> = Vec::new();
    match kind {
        "file.write" => {
            let path = gate_word(evidence, "path");
            if !path.is_empty() {
                parts.push(gate_line(&path, TEXT));
            }
            if gate_flag(evidence, "created") {
                parts.push(gate_note("New file"));
            }
            let diff = gate_word(evidence, "diff");
            if diff.is_empty() {
                parts.push(gate_note("No preview of the change"));
            } else {
                parts.push(diff_body(&diff, 40));
            }
        }
        "mcp.call" => {
            let server = gate_word(evidence, "server");
            let tool = gate_word(evidence, "tool");
            if !server.is_empty() || !tool.is_empty() {
                parts.push(gate_line(&format!("{server}.{tool}"), TEXT));
            }
            let input = evidence
                .get("input")
                .cloned()
                .unwrap_or_else(|| serde_json::Value::Object(Default::default()));
            parts.push(gate_json(&input));
        }
        "config.change" => {
            for row in gate_config_rows(evidence) {
                parts.push(gate_config_row(&row));
            }
        }
        "sandbox.network" => {
            for target in gate_targets(evidence) {
                parts.push(gate_line(&target, TEXT));
            }
            let asked = gate_word(evidence, "command");
            if !asked.is_empty() {
                parts.push(gate_line(&asked, MUTED));
            }
            if gate_flag(evidence, "shared") {
                parts.push(gate_note(
                    "An answer given for the whole conversation also opens them in the sandbox every conversation shares, until Raven restarts.",
                ));
            }
        }
        "shell.exec" => {
            let asked = gate_word(evidence, "command");
            let said = if asked.is_empty() {
                command.to_owned()
            } else {
                asked
            };
            if !said.is_empty() {
                parts.push(gate_line(&said, TEXT));
            }
            let folder = gate_word(evidence, "cwd");
            if !folder.is_empty() {
                parts.push(gate_line(&folder, MUTED));
            }
            let machine = gate_word(evidence, "machine");
            if !machine.is_empty() {
                parts.push(gate_line(&machine, MUTED));
            }
        }
        _ => {
            let account = evidence
                .get("input")
                .cloned()
                .unwrap_or_else(|| evidence.clone());
            if account.is_null() {
                if !command.is_empty() {
                    parts.push(gate_line(command, TEXT));
                }
            } else {
                parts.push(gate_json(&account));
            }
        }
    }
    if gate_flag(evidence, "truncated") {
        parts.push(gate_note("Shortened to what fits -- the rest is not shown"));
    }
    if parts.is_empty() {
        return None;
    }
    Some(col().key("gate-evidence").w_full().gap(7.0).children(parts))
}

/// One row of a configuration change: the setting, the value it has, the
/// value it would have, and what the change would do.
fn gate_config_row(row: &serde_json::Value) -> El {
    let mut parts: Vec<El> = Vec::new();
    let setting = gate_word(row, "setting");
    if !setting.is_empty() {
        parts.push(gate_line(&setting, TEXT));
    }
    let action = gate_word(row, "action");
    if gate_flag(row, "secret") {
        // The value is not on the card: a key is typed on a card of its own
        // once the change is allowed.
        parts.push(gate_note(
            "After you allow, a card of its own asks you for this key. It is saved directly and never goes through Raven.",
        ));
        if !gate_flag(row, "enterable") {
            parts.push(gate_note(
                "This key cannot be entered here; set it in Settings.",
            ));
        } else if gate_word(row, "was") == "set" {
            parts.push(gate_note(
                "A key is already set; entering a new one replaces it.",
            ));
        }
    } else if action == "test" {
        let name = setting.trim_start_matches("subagents.");
        parts.push(gate_note(
            shared_fill(
                "gui.confirm.cfg.test",
                "Run {name} once to check that it works. It spends that agent's own quota.",
                &[("name", name)],
            )
            .as_str(),
        ));
    } else if action == "restart" {
        let said = if gate_word(row, "target") == "restart" {
            "Restart the whole Raven process so the pending changes take effect. Channels reconnect after a few seconds."
        } else {
            "Reload Raven so the pending changes take effect. The process stays up; running work finishes first."
        };
        parts.push(gate_note(said));
    } else if action == "add" {
        for (name, model, lend_key) in gate_agents(row) {
            let said = if lend_key.is_empty() {
                shared_fill("gui.confirm.cfg.add", "Connect {name}", &[("name", &name)])
            } else {
                shared_fill(
                    "gui.confirm.cfg.add_lend",
                    "Connect {name}, started with Raven's {key} key",
                    &[("name", &name), ("key", &lend_key)],
                )
            };
            parts.push(label(said.as_str(), 12.0, 550.0, TEXT));
            if !model.is_empty() {
                parts.push(label(
                    shared_fill(
                        "gui.confirm.cfg.add_model",
                        "Model: {model}",
                        &[("model", &model)],
                    )
                    .as_str(),
                    11.5,
                    500.0,
                    MUTED,
                ));
            }
        }
    } else {
        let (was, now) = gate_before_after(row, &action);
        if !was.is_empty() {
            parts.push(gate_line(&format!("- {was}"), ERROR));
        }
        if !now.is_empty() {
            parts.push(gate_line(&format!("+ {now}"), GREEN));
        }
    }
    let effect = gate_word(row, "effect");
    if !effect.is_empty() {
        let said = gate_effect_words(&effect);
        if !said.is_empty() {
            parts.push(gate_note(said));
        }
    }
    let sensitive = gate_word(row, "sensitive");
    if !sensitive.is_empty() {
        let key = gate_word(row, "sensitive_key");
        let note = if key.is_empty() {
            sensitive
        } else {
            crate::i18n::shared(&format!("gui.confirm.cfg.why.{key}")).unwrap_or(sensitive)
        };
        parts.push(label(
            crate::i18n::shared_fill("gui.confirm.cfg.sensitive", &[("note", &note)]),
            11.5,
            550.0,
            ERROR,
        ));
    }
    col().w_full().gap(4.0).children(parts)
}

/// The rows of a configuration change: a batch is several rows, and a
/// single change is a row of its own.
fn gate_config_rows(evidence: &serde_json::Value) -> Vec<serde_json::Value> {
    match evidence.get("changes") {
        Some(serde_json::Value::Array(rows)) => rows.clone(),
        _ => vec![evidence.clone()],
    }
}

/// The two sides of a configuration change: the value the setting has now,
/// and the value it would have.
fn gate_before_after(row: &serde_json::Value, action: &str) -> (String, String) {
    let unset = gate_unset_words(&gate_word(row, "unset_to"));
    let was = if gate_flag(row, "was_unset") {
        unset.clone()
    } else {
        let mut was = gate_word(row, "was");
        if gate_flag(row, "was_default") {
            was = format!("{was} {}", gate_default_words());
        }
        was
    };
    let now = if action == "unset" {
        if unset.is_empty() {
            gate_default_words()
        } else {
            unset
        }
    } else {
        gate_word(row, "value")
    };
    (was, now)
}

/// The agents a configuration change would connect, by name, model and the
/// key they would borrow.
fn gate_agents(row: &serde_json::Value) -> Vec<(String, String, String)> {
    let Some(agents) = row.get("agents").and_then(serde_json::Value::as_array) else {
        return Vec::new();
    };
    agents
        .iter()
        .map(|agent| {
            let mut name = gate_word(agent, "title");
            if name.is_empty() {
                name = gate_word(agent, "name");
            }
            if name.is_empty() {
                name = gate_word(agent, "preset");
            }
            (
                name,
                gate_word(agent, "model"),
                gate_word(agent, "lend_key"),
            )
        })
        .filter(|(name, _, _)| !name.is_empty())
        .collect()
}

/// The connections a sandboxed request is about, as the engine listed them.
fn gate_targets(evidence: &serde_json::Value) -> Vec<String> {
    let Some(targets) = evidence
        .get("targets")
        .and_then(serde_json::Value::as_array)
    else {
        return Vec::new();
    };
    targets
        .iter()
        .map(|target| {
            let binary = gate_word(target, "binary");
            let host = gate_word(target, "host");
            let port = gate_word(target, "port");
            format!("{binary} -> {host}:{port}")
        })
        .collect()
}

/// What a configuration change does when it lands.
fn gate_effect_words(effect: &str) -> &'static str {
    match effect {
        "immediate" => "Takes effect at once",
        "inert" => "Nothing reads this setting yet",
        "memory_server" => "Restarts the memory server to take effect",
        "next_turn" => "Takes effect from the next message, no restart",
        "reload" => "Takes effect after a reload",
        "restart" => "Takes effect after Raven restarts",
        _ => "",
    }
}

/// The word a setting that carries no value of its own says instead.
fn gate_unset_words(code: &str) -> String {
    match code {
        "main_model" => crate::i18n::localize("(follows the main model)".into()),
        "off" => crate::i18n::localize("(off)".into()),
        _ => String::new(),
    }
}

/// The word a setting that has never been set says instead.
fn gate_default_words() -> String {
    crate::i18n::localize("(default)".into())
}

/// A word the evidence carries, or nothing.
fn gate_word(evidence: &serde_json::Value, key: &str) -> String {
    evidence.get(key).map(gate_text).unwrap_or_default()
}

/// A piece of the evidence as text, whatever shape it arrived in.
fn gate_text(value: &serde_json::Value) -> String {
    match value {
        serde_json::Value::String(text) => text.clone(),
        serde_json::Value::Null => String::new(),
        other => other.to_string(),
    }
}

/// Whether the evidence carries the flag, the way the engine sets it.
fn gate_flag(evidence: &serde_json::Value, key: &str) -> bool {
    evidence.get(key) == Some(&serde_json::Value::Bool(true))
}

/// A line of the evidence, in the face the commands wear.
fn gate_line(line: &str, ink: Tone) -> El {
    text(line)
        .color(color(ink))
        .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
        .wrap_anywhere()
        .selectable(true)
}

/// A note under the evidence, in the face the notes wear.
fn gate_note(note: &str) -> El {
    label(note.to_owned(), 11.5, 500.0, MUTED).wrap_anywhere()
}

/// The JSON of a piece of the evidence, drawn as the code it is.
fn gate_json(value: &serde_json::Value) -> El {
    let json = serde_json::to_string_pretty(value).unwrap_or_default();
    text(json)
        .color(color(MUTED))
        .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
        .wrap_anywhere()
        .selectable(true)
}

/// The words an approval request is asked in: the catalogue's title sentence
/// and the reason under it, keyed by the request's kind and shell family.
fn approval_words(pending: &Approval) -> (String, String) {
    let kind = if pending.kind.trim().is_empty() {
        "unknown"
    } else {
        pending.kind.trim()
    };
    let evidence = &pending.evidence;
    let path = gate_word(evidence, "path");
    let name = path
        .rsplit(['/', '\\'])
        .next()
        .filter(|part| !part.is_empty())
        .unwrap_or(path.as_str())
        .to_owned();
    let mut cwd = gate_word(evidence, "cwd");
    if cwd.is_empty() {
        cwd = gate_word(evidence, "machine");
    }
    let server = gate_word(evidence, "server");
    let tool = gate_word(evidence, "tool");
    let targets: Vec<(String, String)> = evidence
        .get("targets")
        .and_then(serde_json::Value::as_array)
        .map(|rows| {
            rows.iter()
                .map(|target| (gate_word(target, "host"), gate_word(target, "port")))
                .filter(|(host, _)| !host.is_empty())
                .collect()
        })
        .unwrap_or_default();
    let target = targets
        .first()
        .map(|(host, port)| format!("{host}:{port}"))
        .unwrap_or_default();
    let count = targets.len().to_string();
    let who = pending
        .origin
        .as_ref()
        .filter(|origin| origin.kind == "subagent" && !origin.name.trim().is_empty())
        .map(|origin| origin.name.clone())
        .unwrap_or_else(|| "Raven".to_owned());
    let slot = match kind {
        "shell.exec" => {
            let family = pending.family.trim();
            if family.is_empty() {
                "shell".to_owned()
            } else {
                family.to_owned()
            }
        }
        "file.write" => "file_write".to_owned(),
        "mcp.call" => "mcp_call".to_owned(),
        "config.change" => "config_change".to_owned(),
        "sandbox.network" => {
            if targets.len() > 1 {
                "sandbox_network_many".to_owned()
            } else {
                "sandbox_network".to_owned()
            }
        }
        _ => "unknown".to_owned(),
    };
    let vars = [
        ("who", who.as_str()),
        ("cwd", cwd.as_str()),
        ("path", path.as_str()),
        ("name", name.as_str()),
        ("server", server.as_str()),
        ("tool", tool.as_str()),
        ("target", target.as_str()),
        ("count", count.as_str()),
    ];
    let pick = |prefix: &str| {
        let key = format!("{prefix}.{slot}");
        let key = if crate::i18n::shared(&key).is_some() {
            key
        } else {
            format!("{prefix}.unknown")
        };
        crate::i18n::shared_fill(&key, &vars)
    };
    (pick("gui.confirm.title"), pick("gui.confirm.why"))
}

fn approval(state: &State, pending: &Approval) -> El {
    let allow_id = pending.approval_id.clone();
    let deny_id = allow_id.clone();
    let (title, why) = approval_words(pending);
    let mut detail = col()
        .w_full()
        .gap(6.0)
        .max_h(125.0)
        .scroll(ScrollSpec::default());
    // What the reader is judging, laid out by the kind of the request.
    if let Some(evidence) = gate_evidence(&pending.kind, &pending.evidence, &pending.command) {
        detail = detail.child(evidence);
    }
    let mut card = col()
        .key(format!("approval-{}", pending.approval_id))
        .role("dialog")
        .label(title.clone())
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label(title.as_str(), 13.0, 650.0, GOLD))
        .child(label(why.as_str(), 12.5, 500.0, TEXT).wrap_anywhere())
        .child(detail);
    if let Some(Grant::Always(pattern)) = pending.grant() {
        card = card.child(
            label(
                shared_fill(
                    "gui.confirm.always_rule",
                    "Always allow saves the rule {pattern}, for every working directory",
                    &[("pattern", &pattern)],
                )
                .as_str(),
                12.0,
                500.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    let deny_word = shared_word("gui.confirm.deny", "Deny");
    let allow_word = shared_word("gui.confirm.allow", "Allow once");
    let mut buttons = row().w_full().justify_end().gap(8.0).child(button(
        "deny",
        deny_word.as_str(),
        false,
        state.can_switch(),
        move |s| s.respond(&deny_id, Decision::Deny),
    ));
    match pending.grant() {
        Some(Grant::Session) => {
            let id = allow_id.clone();
            let word = shared_word("gui.confirm.allow_session", "Allow for this session");
            buttons = buttons.child(button(
                "allow-session",
                word.as_str(),
                false,
                state.can_switch(),
                move |s| s.respond(&id, Decision::AllowSession),
            ));
        }
        Some(Grant::Always(_)) => {
            let id = allow_id.clone();
            let word = shared_word("gui.confirm.always", "Always allow");
            buttons = buttons.child(button(
                "allow-always",
                word.as_str(),
                false,
                state.can_switch(),
                move |s| s.respond(&id, Decision::AllowAlways),
            ));
        }
        None => {}
    }
    let id = allow_id.clone();
    card.child(buttons.child(button(
        "allow",
        allow_word.as_str(),
        true,
        state.can_switch(),
        move |s| s.respond(&id, Decision::Allow),
    )))
}

/// The line that says a rule was saved, and the way to take it back.
fn granted_rule(state: &State, rule: &SavedRule) -> El {
    let pattern = rule.pattern.clone();
    row()
        .key("approval-grant")
        .w_full()
        .gap(10.0)
        .center_y()
        .child(
            label(
                shared_fill(
                    "gui.confirm.land.always",
                    "Won't ask again for: {pattern}, in every working directory",
                    &[("pattern", &pattern)],
                )
                .as_str(),
                12.5,
                500.0,
                MUTED,
            )
            .grow(1.0)
            .wrap_anywhere(),
        )
        .child(button(
            "approval-undo",
            shared_word("gui.undo", "Undo").as_str(),
            false,
            state.can_switch(),
            State::revoke_rule,
        ))
}

fn confirm_card(state: &State, request: &ConfirmRequest) -> El {
    let title = shared_word("gui.confirm.title", "Approval needed");
    let deny_word = shared_word("gui.confirm.deny", "Deny");
    let allow_word = shared_word("gui.confirm.allow", "Allow once");
    col()
        .key("confirm-card")
        .role("dialog")
        .label(title.clone())
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label(title.as_str(), 13.0, 650.0, GOLD))
        .child(label(request.prompt.as_str(), 13.0, 500.0, TEXT).wrap_anywhere())
        .child(
            row()
                .w_full()
                .justify_end()
                .gap(8.0)
                .child(button(
                    "confirm-cancel",
                    deny_word.as_str(),
                    false,
                    !state.ask_busy,
                    |s: &mut State| s.answer_confirm(false),
                ))
                .child(button(
                    "confirm-ok",
                    allow_word.as_str(),
                    true,
                    !state.ask_busy,
                    |s: &mut State| s.answer_confirm(true),
                )),
        )
}

fn question_number(index: usize, total: usize) -> String {
    shared_fill(
        "gui.clarify.step_aria",
        "Question {n} of {m}",
        &[
            ("n", &(index.saturating_add(1)).to_string()),
            ("m", &total.to_string()),
        ],
    )
}

fn clarify_progress(form: &ClarifyForm) -> El {
    let mut progress = row()
        .key("clarify-progress")
        .w_full()
        .flex_wrap()
        .gap(5.0)
        .center_y();
    for index in 0..form.total {
        let position = index.checked_sub(form.offset);
        let step = position.and_then(|i| form.steps.get(i));
        let current = position == Some(form.at);
        let enabled = form.enabled() && position.is_some_and(|i| i <= form.reached);
        let skipped = step.is_some_and(|s| s.skipped);
        let answered = step.is_none_or(|s| s.filled());
        let mut name = question_number(index, form.total);
        let mut title = (index + 1).to_string();
        if skipped {
            let status = crate::i18n::tr("Skipped");
            title.push_str(&format!(" {status}"));
            name.push_str(&format!(", {status}"));
        } else if answered {
            name.push_str(&format!(", {}", crate::i18n::tr("Answered")));
        }
        let ink = if current {
            BASE
        } else if enabled {
            TEXT
        } else {
            MUTED
        };
        let mut control = row()
            .key(format!("clarify-step-{index}"))
            .role("button")
            .label(name)
            .focusable(enabled)
            .disabled(!enabled)
            .center()
            .h(28.0)
            .min_w(28.0)
            .px(7.0)
            .gap(4.0)
            .radius(CTL_R)
            .fill(color(if current { GOLD } else { PANEL }))
            .child(label(title, 12.0, 600.0, ink));
        if current {
            control = control.current(rune::Current::True);
        }
        if answered && !skipped {
            control = control.child(glyph(&icons::TICK, 12.0, if current { BASE } else { GOLD }));
        }
        if enabled && let Some(to) = position {
            control = control.on_press(move |s: &mut State| s.jump_clarify(to));
        }
        progress = progress.child(control);
    }
    progress
}

fn clarify_card(state: &State, form: &ClarifyForm) -> El {
    let step = form.current();
    let question = &step.question;
    let enabled = form.enabled();
    let folded = state.clarify_folded;
    let heading = if form.total > 1 {
        question_number(form.offset + form.at, form.total)
    } else {
        shared_word("gui.qa.q", "Question")
    };
    let aria = shared_word("gui.clarify.aria", "Raven needs more from you");
    let fold_word = if folded {
        shared_word("gui.clarify.unfold", "Unfold")
    } else {
        shared_word("gui.clarify.fold", "Fold")
    };
    let skip_aria = shared_word("gui.clarify.skip_aria", "Skip this question");
    let top = row()
        .key("clarify-head")
        .w_full()
        .center_y()
        .gap(8.0)
        .child(label(heading, 13.0, 650.0, GOLD).grow(1.0))
        .child(
            row()
                .key("clarify-fold")
                .role("button")
                .label(fold_word.clone())
                .help(fold_word)
                .focusable(true)
                .size(24.0, 24.0)
                .center()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(
                    glyph(&icons::CHEVRON_DOWN, 13.0, MUTED).icon_rotation(if folded {
                        -std::f32::consts::FRAC_PI_2
                    } else {
                        0.0
                    }),
                )
                .on_press(|s: &mut State| s.toggle_clarify_fold()),
        )
        .child(
            row()
                .key("clarify-skip-top")
                .role("button")
                .label(skip_aria.clone())
                .help(skip_aria)
                .focusable(enabled)
                .disabled(!enabled)
                .size(24.0, 24.0)
                .center()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::CLOSE, 13.0, MUTED))
                .on_press(|s: &mut State| s.skip_clarify()),
        );
    let mut card = col()
        .key("clarify-card")
        .role("dialog")
        .label(aria)
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(top);
    if form.steps.len() > 1 {
        card = card.child(clarify_progress(form));
    }
    if !question.header.is_empty() {
        card = card.child(
            label(question.header.as_str(), 13.0, 600.0, TEXT)
                .key("clarify-header")
                .wrap_anywhere(),
        );
    }
    card = card.child(
        label(question.question.as_str(), 13.0, 500.0, TEXT)
            .key("clarify-question")
            .wrap_anywhere(),
    );
    if folded {
        return card;
    }
    if question.multi_select {
        card = card.child(
            label(
                shared_word("gui.clarify.multi_hint", "Select all that apply").as_str(),
                11.5,
                500.0,
                MUTED,
            )
            .key("clarify-multi-hint"),
        );
    }
    if !question.choices().is_empty() {
        let mut choices = col().key("clarify-choices").w_full().gap(6.0);
        for (index, choice) in question.choices().iter().enumerate() {
            let picked = step.selected.contains(&index);
            let mut control = clarify_choice(question, index, choice, picked, enabled);
            if enabled {
                control = control.on_press(move |s: &mut State| s.toggle_clarify_choice(index));
            }
            choices = choices.child(control);
        }
        card = card.child(choices);
    }
    let request_id = form.request_id.clone();
    let at = form.at;
    let placeholder = if question.choices().is_empty() {
        shared_word("gui.clarify.ph", "Write your answer...")
    } else {
        shared_word("gui.clarify.other_ph", "Other - write your own answer...")
    };
    let answer = text_input(&step.text, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("clarify-answer")
        .label(shared_word("gui.qa.a", "Answer"))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(placeholder, color(MUTED))
        .disabled(form.sending)
        .on_edit_opt(move |s: &mut State| {
            let form = s.clarify_mut()?;
            (form.request_id == request_id && form.at == at && !form.sending)
                .then(|| &mut form.current_mut().text)
        })
        .on_input_change(|s: &mut State, _| {
            if let Some(form) = s.clarify_mut() {
                form.current_mut().edited();
            }
        })
        .on_submit(|s: &mut State, _| s.submit_clarify());
    card = card.child(
        col()
            .key("clarify-field")
            .w_full()
            .radius(6.0)
            .fill(color(BASE))
            .border_sides([1.0; 4], color(RULE))
            .child(answer),
    );
    if let Some(message) = &form.error {
        card = card.child(
            label(message, 12.5, 500.0, ERROR)
                .key("clarify-error")
                .wrap_anywhere(),
        );
    }
    let mut actions = row()
        .key("clarify-actions")
        .w_full()
        .flex_wrap()
        .justify_end()
        .gap(8.0);
    if at > 0 {
        actions = actions.child(button(
            "clarify-back",
            shared_word("gui.clarify.back", "Back").as_str(),
            false,
            enabled,
            move |s| s.jump_clarify(at - 1),
        ));
    }
    let forward = if !form.last() {
        shared_word("gui.clarify.next", "Next")
    } else if form.steps.len() > 1 {
        shared_word("gui.clarify.submit", "Submit")
    } else if question.multi_select {
        shared_word("gui.clarify.submit", "Submit")
    } else {
        shared_word("gui.qa.a", "Answer")
    };
    card.child(
        actions
            .child(button(
                "clarify-skip",
                shared_word("gui.clarify.skip", "Skip").as_str(),
                false,
                enabled,
                State::skip_clarify,
            ))
            .child(button(
                "clarify-submit",
                forward.as_str(),
                true,
                form.can_forward(),
                State::submit_clarify,
            )),
    )
}

/// Whether the tool would pick this choice itself: the engine names the
/// one it would take, and the card says so beside it.
fn clarify_recommended(request: &ClarifyQuestion, choice: &str) -> bool {
    !request.recommended.is_empty() && request.recommended == choice
}

/// A choice on the clarify card: the answer itself, and the mark that says
/// the tool would pick it itself.
fn clarify_choice(
    request: &ClarifyQuestion,
    index: usize,
    choice: &str,
    picked: bool,
    enabled: bool,
) -> El {
    let recommended = clarify_recommended(request, choice);
    let (bg, hover, ink) = button_colors(picked, enabled);
    let mut control = row()
        .key(&format!("clarify-choice-{index}"))
        .role(if request.multi_select {
            "checkbox"
        } else {
            "radio"
        })
        .checked(picked)
        .label(choice)
        .focusable(enabled)
        .disabled(!enabled)
        .w_full()
        .h(36.0)
        .px(13.0)
        .gap(8.0)
        .center()
        .radius(CTL_R)
        .fill(color(bg))
        .hover_fill(color(hover))
        .press_fill(color(if picked { GO_PRESS } else { SELECTED }))
        .press_scale(0.97)
        .child(label(choice, 13.0, 600.0, ink));
    if recommended {
        control = control.child(
            row()
                .key(&format!("clarify-recommended-{index}"))
                .label(crate::i18n::localize("Recommended".into()))
                .h(18.0)
                .px(7.0)
                .radius(9.0)
                .fill(color(if picked { BASE } else { WASH }))
                .child(label("Recommended", 10.0, 600.0, GOLD)),
        );
    }
    control
}

fn credential_card(state: &State, request: &CredentialRequest) -> El {
    let mut input = text_input(
        &state.credential_value,
        TextStyle::new(13.0, 450.0).lh(19.0),
    )
    .key("credential-value")
    .label(request.label.clone())
    .secure()
    .w_full()
    .h(34.0)
    .px(9.0)
    .color(color(TEXT))
    .placeholder(
        shared_word("gui.confirm.cred.placeholder", "Paste it here"),
        color(MUTED),
    )
    .on_edit(|s: &mut State| &mut s.credential_value)
    .on_submit(|s: &mut State, _| s.submit_credential());
    if state.ask_busy {
        input = input.disabled(true);
    }
    let title = shared_word("gui.confirm.cred.title", "Enter a key");
    let mut card = col()
        .key("credential-card")
        .role("dialog")
        .label(title.clone())
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label(title.as_str(), 13.0, 650.0, GOLD))
        .child(label(request.label.as_str(), 13.0, 600.0, TEXT).wrap_anywhere());
    if !request.note.is_empty() {
        card = card.child(label(request.note.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    }
    let note = if request.replaces {
        shared_word(
            "gui.confirm.cred.replaces",
            "One is already set; what you enter replaces it.",
        )
    } else {
        shared_word(
            "gui.confirm.cred.hint",
            "Saved straight into the settings. Raven never sees it.",
        )
    };
    card = card.child(label(note.as_str(), 11.5, 500.0, MUTED));
    card = card
        .child(
            col()
                .w_full()
                .radius(6.0)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE))
                .child(input),
        )
        .child(
            row()
                .w_full()
                .justify_end()
                .gap(8.0)
                .child(button(
                    "credential-skip",
                    shared_word("gui.confirm.cred.skip", "Skip").as_str(),
                    false,
                    !state.ask_busy,
                    State::skip_credential,
                ))
                .child(button(
                    "credential-save",
                    if state.ask_busy {
                        shared_word("gui.confirm.cred.saving", "Saving...")
                    } else {
                        shared_word("gui.confirm.cred.save", "Save")
                    }
                    .as_str(),
                    true,
                    !state.ask_busy,
                    State::submit_credential,
                )),
        );
    card
}

fn user_content(entry: &Entry, folded: bool, expanded: bool, ink: Color) -> El {
    let (body, attachments) = split_attachments(&entry.text);
    // The pictures stand on their own above the question; what is left are
    // the files, which head the sentence the way they headed the draft.
    let files: Vec<&String> = attachments
        .iter()
        .filter(|path| !is_image_path(path))
        .collect();
    let mut content = col().w_full().gap(6.0);
    if !files.is_empty() {
        let mut tray = row().w_full().flex_wrap().gap(6.0);
        if files.len() > 2 && !expanded {
            tray = tray.child(ask_files_button(entry.id, files.len()));
        } else {
            for (index, path) in files.iter().enumerate() {
                tray = tray.child(attachment_chip(entry.id, index, path));
            }
        }
        content = content.child(tray);
    }
    if !body.trim().is_empty() {
        let mut body_text = text(body.trim().to_owned())
            .font(TextStyle::new(FS_BODY, 400.0).lh(BODY_LINE))
            .color(ink)
            .wrap_anywhere()
            .selectable(true);
        if folded {
            body_text = body_text.max_lines(ASK_CLIP_LINES);
        }
        content = content.child(body_text);
    }
    content
}

/// The size a question's picture is laid out at: the web client's frame rule,
/// capped at 280x200 and keeping the picture's own proportions.
fn ask_photo_size(
    state: &State,
    path: &str,
    known: &BTreeMap<String, (u32, u32)>,
    square: bool,
) -> (f32, f32) {
    if square {
        return (84.0, 84.0);
    }
    let dimensions = state
        .pictures
        .get(path)
        .map(|pixels| pixels.size())
        .or_else(|| known.get(path).copied());
    let (width, height) = match dimensions {
        Some((width, height)) if width > 0 && height > 0 => (width as f32, height as f32),
        _ => (4.0, 3.0),
    };
    let ratio = width / height;
    let width = width.min(280.0).min(200.0 * ratio).max(1.0);
    (width, (width / ratio).max(1.0))
}

fn ask_photo_shot(
    state: &State,
    id: u64,
    path: &str,
    known: &BTreeMap<String, (u32, u32)>,
    square: bool,
    interactive: bool,
) -> El {
    let name = path.rsplit('/').next().unwrap_or(path).to_owned();
    let key = format!("ask-photo-{id}-{name}");
    let Some(pixels) = state.pictures.get(path) else {
        return row()
            .key(key)
            .label(name.as_str())
            .h(28.0)
            .px(10.0)
            .center()
            .radius(8.0)
            .fill(color(RAISED))
            .border_sides([1.0; 4], color(LINE))
            .child(label(name.as_str(), 11.5, 500.0, MUTED));
    };
    let (width, height) = ask_photo_size(state, path, known, square);
    let fit = if square {
        SurfaceFit::Fill
    } else {
        SurfaceFit::Fit
    };
    let label_text = shared_fill("gui.img.open", "Open {name}", &[("name", name.as_str())]);
    let mut shot = el()
        .key(key)
        .size(width, height)
        .radius(if square { 12.0 } else { 10.0 })
        .fill(color(RAISED))
        .border_sides([1.0; 4], color(LINE))
        .pixels_fit(pixels, fit);
    if interactive {
        let opened = pixels.clone();
        let shown = name.clone();
        shot = shot
            .label(label_text.as_str())
            .role("button")
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .help(label_text)
            .on_press(move |s: &mut State| {
                s.open_lightbox(opened.clone(), shown.clone());
            });
    } else {
        shot = shot.a11y_hidden();
    }
    shot
}

/// The pictures a question carries: each one a button that opens it on its
/// own, the way the web client shows them above the question. More than
/// three stand as a pile with a count until the reader expands them.
fn ask_photos(state: &State, entry: &Entry, expanded: bool) -> Option<El> {
    let (_, attachments) = split_attachments(&entry.text);
    let photos: Vec<&String> = attachments
        .iter()
        .filter(|path| is_image_path(path))
        .collect();
    if photos.is_empty() {
        return None;
    }
    let known = crate::app::runtime_image_sizes(&entry.text);
    let square = photos.len() > 1;
    let mut shots = row()
        .key(format!("ask-photos-{}", entry.id))
        .gap(6.0)
        .items_end();
    if photos.len() > 3 && !expanded {
        let first = photos[0];
        let mut stack = col().size(84.0, 84.0);
        stack = stack
            .child(
                col()
                    .size(84.0, 84.0)
                    .radius(12.0)
                    .fill(color(RAISED))
                    .border_sides([1.0; 4], color(LINE))
                    .pin(Some(8.0), Some(8.0), None, None),
            )
            .child(
                col()
                    .size(84.0, 84.0)
                    .radius(12.0)
                    .fill(color(RAISED))
                    .border_sides([1.0; 4], color(LINE))
                    .pin(Some(4.0), Some(4.0), None, None),
            )
            .child(ask_photo_shot(state, entry.id, first, &known, true, false));
        let count = format!("\u{00d7}{}", photos.len());
        let mut pile = col()
            .key(format!("ask-photo-pile-{}", entry.id))
            .role("button")
            .label(shared_word("gui.att.show_all", "Show every attachment"))
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .size(84.0, 84.0)
            .child(stack)
            .child(
                row()
                    .h(18.0)
                    .min_w(21.0)
                    .px(5.0)
                    .center()
                    .radius(9.0)
                    .fill(color(BASE).alpha(0.76))
                    .child(mono_label(count, 11.0, 500.0, INK_ON_ACCENT))
                    .pin(None, Some(5.0), Some(5.0), None),
            );
        let id = entry.id;
        pile = pile.on_press(move |s: &mut State| s.toggle_ask_files(id));
        shots = shots.child(row().pr(8.0).pb(8.0).child(pile));
    } else {
        for path in photos {
            shots = shots.child(ask_photo_shot(state, entry.id, path, &known, square, true));
        }
    }
    Some(shots)
}

/// The file a question carries: a button that opens it in the desk.
fn attachment_chip(id: u64, index: usize, path: &str) -> El {
    let name = path
        .rsplit(|ch| ch == '/' || ch == '\\')
        .next()
        .filter(|name| !name.is_empty())
        .unwrap_or(path)
        .to_owned();
    let target = path.to_owned();
    row()
        .key(format!("ask-file-{id}-{index}"))
        .role("button")
        .label(name.as_str())
        .focusable(true)
        .max_w(240.0)
        .center_y()
        .gap(6.0)
        .px(10.0)
        .py(3.0)
        .radius(8.0)
        .fill(color(BUBBLE_ATT))
        .hover_fill(color(BUBBLE_ATT_ON))
        .transition(appear())
        .child(glyph(&icons::FILE_01, 14.0, BUBBLE_ATT_INK))
        .child(
            label(name.as_str(), 12.0, 450.0, BUBBLE_ATT_INK)
                .shrink()
                .truncate(),
        )
        .help(path)
        .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.desk_open_path(&target);
        })
}

/// The button that shows every file a question carries.
fn ask_files_button(id: u64, count: usize) -> El {
    let text = crate::i18n::shared_fill("gui.att.n_files", &[("n", &count.to_string())]);
    row()
        .key(format!("ask-files-{id}"))
        .role("button")
        .label(shared_word("gui.att.show_all", "Show every attachment"))
        .focusable(true)
        .center_y()
        .gap(6.0)
        .px(10.0)
        .py(3.0)
        .radius(8.0)
        .fill(color(BUBBLE_ATT))
        .hover_fill(color(BUBBLE_ATT_ON))
        .child(glyph(&icons::FILE_01, 14.0, BUBBLE_ATT_INK))
        .child(label(text.as_str(), 12.0, 450.0, BUBBLE_ATT_INK))
        .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.toggle_ask_files(id);
        })
}

/// The button under a long question: it opens the rest of it, or folds it
/// back to what the transcript shows at once.
fn ask_clip_button(id: u64, open: bool) -> El {
    let text = if open {
        shared_word("gui.ask.collapse", "Collapse")
    } else {
        shared_word("gui.ask.expand", "Show full message")
    };
    row()
        .key(format!("ask-clip-{id}"))
        .role("button")
        .label(text.as_str())
        .focusable(true)
        .expanded(open)
        .center_y()
        .px(8.0)
        .py(2.0)
        .radius(6.0)
        .hover_fill(color(SURFACE))
        .child(label(text.as_str(), 12.0, 450.0, MUTED))
        .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.toggle_ask_clip(id);
        })
}

fn composer_slash_rows(text: &str) -> Vec<(&'static str, &'static str)> {
    let trimmed = text.trim_start();
    if !trimmed.starts_with('/')
        || trimmed.contains('\n')
        || trimmed.chars().any(char::is_whitespace)
    {
        return Vec::new();
    }
    [
        ("/compress", "Compact the conversation now"),
        ("/clear", "Clear this conversation"),
    ]
    .into_iter()
    .filter(|(command, _)| command.starts_with(trimmed))
    .collect()
}

fn templates_panel(state: &State) -> El {
    let mut panel = col()
        .key("templates-panel")
        .w_full()
        .gap(8.0)
        .transition(appear());
    let selected = state.template_selected.as_ref().and_then(|name| {
        state
            .templates
            .as_ref()?
            .iter()
            .find(|template| &template.name == name)
    });
    if let Some(template) = selected {
        let pick_name = template.name.clone();
        panel = panel.child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(button(
                    "template-back",
                    shared_word("gui.tpl.back", "All templates").as_str(),
                    false,
                    true,
                    State::close_template,
                ))
                .child(
                    label(template.label.as_str(), 13.0, 600.0, TEXT)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(button(
                    "template-use",
                    shared_word("gui.tpl.use", "Use this template").as_str(),
                    true,
                    true,
                    move |s: &mut State| s.pick_template(&pick_name),
                )),
        );
        if state.template_pages_busy {
            panel = panel.child(label(
                shared_word("gui.tpl.pages_loading", "Loading the pages...").as_str(),
                12.5,
                500.0,
                MUTED,
            ));
        } else if let Some(pages) = &state.template_pages {
            if pages.is_empty() {
                panel = panel.child(label(
                    shared_word(
                        "gui.tpl.pages_none",
                        "This host cannot render the pages; the template is still usable.",
                    )
                    .as_str(),
                    12.5,
                    500.0,
                    MUTED,
                ));
            } else {
                let index = state.template_page.min(pages.len() - 1);
                let total = pages.len();
                panel = panel.child(
                    col()
                        .w_full()
                        .h(170.0)
                        .radius(8.0)
                        .fill(color(BASE))
                        .border_sides([1.0; 4], color(RULE))
                        .child(
                            el().w_full()
                                .h_full()
                                .pixels_fit(&pages[index], SurfaceFit::Fit),
                        ),
                );
                panel = panel.child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(8.0)
                        .child(button(
                            "template-prev",
                            shared_word("gui.tpl.prev", "Previous page").as_str(),
                            false,
                            index > 0,
                            State::template_page_prev,
                        ))
                        .child(label(
                            shared_fill(
                                "gui.tpl.page",
                                "{n} / {total}",
                                &[
                                    ("n", &(index + 1).to_string()),
                                    ("total", &total.to_string()),
                                ],
                            ),
                            12.0,
                            500.0,
                            MUTED,
                        ))
                        .child(button(
                            "template-next",
                            shared_word("gui.tpl.next", "Next page").as_str(),
                            false,
                            index + 1 < total,
                            State::template_page_next,
                        ))
                        .child(label(
                            in_parens(&template.name, &file_size(template.size)),
                            11.5,
                            450.0,
                            MUTED,
                        )),
                );
            }
        } else {
            panel = panel.child(label(
                shared_word("gui.tpl.pages_loading", "Loading the pages...").as_str(),
                12.5,
                500.0,
                MUTED,
            ));
        }
        return panel;
    }
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .child(label(
                shared_word("gui.tpl.title", "Pick a deck template").as_str(),
                12.5,
                600.0,
                MUTED,
            ))
            .child(
                row()
                    .gap(6.0)
                    .child(button(
                        "templates-refresh",
                        "Refresh",
                        false,
                        !state.templates_busy,
                        State::refresh_templates,
                    ))
                    .child(button(
                        "templates-close",
                        shared_word("gui.tpl.close", "Close").as_str(),
                        false,
                        true,
                        State::toggle_templates,
                    )),
            ),
    );
    panel = panel.child(label(
        shared_word(
            "gui.tpl.hint",
            "The deck is built on the template you pick, by the deck engine. Skip this to have it designed from scratch.",
        )
        .as_str(),
        11.5,
        450.0,
        MUTED,
    )
    .wrap_anywhere());
    if let Some(status) = &state.templates_status {
        panel = panel.child(label(status.as_str(), 12.0, 500.0, MUTED).wrap_anywhere());
    }
    match &state.templates {
        None => {
            panel = panel.child(label(
                if state.templates_busy {
                    shared_word("gui.tpl.loading", "Loading the templates...")
                } else {
                    shared_word(
                        "gui.tpl.unavailable",
                        "The deck engine is not installed here, so there are no templates to pick from.",
                    )
                }
                .as_str(),
                12.5,
                500.0,
                MUTED,
            ));
        }
        Some(_) if !state.templates_available => {
            panel = panel.child(label(
                shared_word(
                    "gui.tpl.unavailable",
                    "The deck engine is not installed here, so there are no templates to pick from.",
                )
                .as_str(),
                12.5,
                500.0,
                MUTED,
            ));
        }
        Some(rows) if rows.is_empty() => {
            panel = panel.child(label(
                shared_word("gui.tpl.none", "No deck templates are installed here.").as_str(),
                12.5,
                500.0,
                MUTED,
            ));
        }
        Some(rows) => {
            let mut grid = col()
                .w_full()
                .gap(6.0)
                .max_h(300.0)
                .scroll(ScrollSpec::default());
            for pair in rows.chunks(2) {
                let mut line = row().w_full().gap(6.0);
                for template in pair {
                    let name = template.name.clone();
                    let caption = if template.label.is_empty() {
                        template.name.clone()
                    } else {
                        template.label.clone()
                    };
                    let card = col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(4.0)
                        .padding(5.0)
                        .radius(8.0)
                        .fill(color(BASE))
                        .border_sides([1.0; 4], color(RULE))
                        .child(match &template.cover {
                            Some(cover) => {
                                el().w_full().h(110.0).pixels_fit(cover, SurfaceFit::Fit)
                            }
                            None => col()
                                .w_full()
                                .h(110.0)
                                .center()
                                .radius(6.0)
                                .fill(color(PANEL))
                                .child(label(caption.clone(), 12.0, 600.0, TEXT)),
                        })
                        .child(
                            row()
                                .w_full()
                                .center_y()
                                .gap(6.0)
                                .child(
                                    label(caption.clone(), 12.0, 600.0, TEXT)
                                        .shrink()
                                        .truncate(),
                                )
                                .child(label(file_size(template.size), 10.5, 450.0, MUTED)),
                        )
                        .key(format!("template-{}", template.name))
                        .role("button")
                        .label(caption)
                        .on_press(move |s: &mut State| s.open_template(&name));
                    line = line.child(card);
                }
                if pair.len() == 1 {
                    line = line.child(el().grow(1.0));
                }
                grid = grid.child(line);
            }
            panel = panel.child(grid);
            if state.templates_pending {
                panel = panel.child(label(
                    "Some covers are still rendering; press Refresh to update.",
                    11.5,
                    450.0,
                    MUTED,
                ));
            }
        }
    }
    panel
}

const ORB_D: f32 = 30.0;
const ORB_OVERLAP: f32 = 9.0;
const ORB_STEP: f32 = 21.0;
const ORB_CHIP: f32 = 37.5;
const ORB_ROOM: f32 = 459.0;

pub fn orbs_that_fit(total: usize, room: f32) -> usize {
    let total_f = total as f32;
    if ORB_OVERLAP + ORB_STEP * total_f <= room {
        return total;
    }
    let fits = ((room - ORB_CHIP) / ORB_STEP).floor();
    let fits = if fits.is_finite() { fits.max(1.0) } else { 1.0 };
    total.min(fits as usize)
}

fn orb_monogram(name: &str) -> String {
    let words: Vec<&str> = name
        .split(|c: char| !c.is_alphanumeric())
        .filter(|word| !word.is_empty())
        .collect();
    match words.as_slice() {
        [] => "?".into(),
        [one] => one.chars().take(2).flat_map(char::to_uppercase).collect(),
        [first, second, ..] => {
            let mut mono = String::new();
            if let Some(c) = first.chars().next() {
                mono.extend(c.to_uppercase());
            }
            if let Some(c) = second.chars().next() {
                mono.extend(c.to_uppercase());
            }
            mono
        }
    }
}

fn orb_ball(state: &State, orb: &SubagentOrb, left: f32) -> El {
    let label = crate::i18n::shared_fill("gui.live.orb_label", &[("name", &orb.name)]);
    let inner_size = if orb.own { ORB_D } else { 18.0 };
    let mark = agent_mark_el(
        state,
        orb.preset.as_deref(),
        orb.own,
        Some(orb.name.as_str()),
        "live",
        false,
        inner_size,
        format!("orb-mark-{}", orb.key),
    );
    let mark = if orb.own {
        mark
    } else {
        col().size(18.0, 18.0).center().child(mark)
    };
    let (kind, task, node) = (orb.kind.clone(), orb.task.clone(), orb.node.clone());
    el().key(format!("subagent-orb-{}", orb.key))
        .role("button")
        .label(label)
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut State| s.open_task_node(&kind, &task, &node))
        .absolute(left, 0.0)
        .size(ORB_D, ORB_D)
        .radius(ORB_D / 2.0)
        .fill(color(PLATE))
        .border_sides([1.5; 4], color(if orb.own { GOLD } else { AMBER_DP }))
        .center()
        .child(mark)
}

fn subagent_orbs(state: &State, orbs: &[SubagentOrb]) -> Option<El> {
    if orbs.is_empty() {
        return None;
    }
    let fit = orbs_that_fit(orbs.len(), ORB_ROOM);
    let more = orbs.len() - fit;
    let names = orbs
        .iter()
        .map(|orb| orb.name.as_str())
        .collect::<Vec<_>>()
        .join(", ");
    let accessible = if orbs.len() == 1 {
        crate::i18n::shared_fill("gui.live.orbs_label_one", &[("names", &names)])
    } else {
        crate::i18n::shared_fill(
            "gui.live.orbs_label_n",
            &[("n", &orbs.len().to_string()), ("names", &names)],
        )
    };
    let width = ORB_STEP * fit as f32 + if more > 0 { ORB_CHIP } else { ORB_OVERLAP };
    let mut stack = row()
        .key("subagent-orbs")
        .role("group")
        .label(accessible)
        .size(width, ORB_D);
    if more > 0 {
        stack = stack.child(
            el().key("subagent-orbs-more")
                .absolute(ORB_STEP * fit as f32, 0.0)
                .size(ORB_CHIP, ORB_D)
                .radius(ORB_D / 2.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .center()
                .a11y_hidden()
                .child(label(format!("+{more}"), 11.5, 600.0, MUTED)),
        );
    }
    for (index, orb) in orbs.iter().take(fit).enumerate().rev() {
        stack = stack.child(orb_ball(state, orb, ORB_STEP * index as f32));
    }
    Some(stack)
}

const WELCOME_TEAM: [(&str, &str, &str); 5] = [
    ("Raven-Research", "raven-research", "gui.brand.research"),
    ("Raven-Code", "raven-code", "gui.brand.code"),
    ("Raven", "raven", "gui.brand.team"),
    ("Raven-Design", "raven-design", "gui.brand.design"),
    ("Raven-Oncall", "raven-oncall", "gui.brand.oncall"),
];

fn is_fresh(state: &State) -> bool {
    state.entries.is_empty() && !state.opening && !state.reads_imported()
}

const FOUR_STAR_PATH: &str = "M50 0 L62 38 L100 50 L62 62 L50 100 L38 62 L0 50 L38 38 Z";

fn star_decoration(width: f32, height: f32, ink: Color) -> El {
    el().size(width, height).a11y_hidden().shape(
        rune::Shape::new()
            .view_box(100.0, 100.0)
            .fill_svg(FOUR_STAR_PATH, ink),
    )
}

fn greeting_underline(ink: Color) -> El {
    el().pin(Some(0.0), None, Some(0.0), Some(-5.0))
        .h(6.0)
        .a11y_hidden()
        .rotate(-2.0_f32.to_radians())
        .shape_with(move |[width, _], _| {
            let mut points = Vec::with_capacity(25);
            for index in 0..=24 {
                let t = index as f32 / 24.0;
                let x = width * t;
                let y = 1.0 + 4.0 * (1.0 - (std::f32::consts::PI * t).sin());
                points.push([x, y]);
            }
            rune::Shape::new().stroke(points, 3.0, ink)
        })
}

fn welcome_dots(width: f32, height: f32) -> El {
    let mut dots = rune::Shape::new();
    let cx = width * 0.5;
    let cy = height * 0.5;
    let mut y = cy % 16.0;
    while y < height {
        let mut x = cx % 16.0;
        while x < width {
            let distance = ((x - cx) / (width * 0.65)).hypot((y - cy) / (height * 0.59));
            if distance < 0.87 {
                let alpha = 0.3 * (1.0 - distance / 0.87);
                dots = dots.fill(
                    vec![
                        [x - 1.0, y - 0.4],
                        [x - 0.4, y - 1.0],
                        [x + 0.4, y - 1.0],
                        [x + 1.0, y - 0.4],
                        [x + 1.0, y + 0.4],
                        [x + 0.4, y + 1.0],
                        [x - 0.4, y + 1.0],
                        [x - 1.0, y + 0.4],
                    ],
                    color(WARM).alpha(alpha),
                );
            }
            x += 16.0;
        }
        y += 16.0;
    }
    el().key("welcome-dots")
        .size(width, height)
        .shape(dots)
        .a11y_hidden()
}

const WELCOME_COLUMN: f32 = 800.0;

fn welcome(state: &State, layout: Layout, available: f32) -> El {
    let brand_width = layout.chat_width(state);
    let height = (layout.width * 0.25 + 105.0)
        .clamp(265.0, 355.0)
        .min(available);
    let room = height - 34.0;
    if room <= 160.0 || brand_width <= 280.0 {
        return col().key("brand");
    }
    let compact = brand_width <= 730.0 || room <= 315.0;
    let (greeting_size, max_ratio) = if room <= 285.0 {
        (24.0, 1.5)
    } else if compact {
        ((brand_width * 0.066).clamp(22.0, 30.0), 2.15)
    } else {
        ((brand_width * 0.04).clamp(28.0, 44.0), 2.5)
    };
    let content_width = brand_width * 0.92;
    let flock_width = content_width.min(WELCOME_COLUMN).min(room * max_ratio);
    let cell = flock_width / 5.17;
    let selected = state.welcome_selected.min(WELCOME_TEAM.len() - 1);
    let (name, _, role_key) = WELCOME_TEAM[selected];
    let hello = if name == "Raven" {
        shared_word("gui.brand.hello", "Hi, I'm ")
    } else {
        String::new()
    };
    let greeting = format!("{hello}{name}");
    let role = crate::i18n::shared_fill(role_key, &[("name", name)]);
    let caption_size = if compact {
        (brand_width * 0.0345).min(room * 0.06).clamp(11.0, 14.0)
    } else {
        (8.0 + brand_width * 0.0085).clamp(14.0, 15.0)
    };
    let caption_height = caption_size * if compact { 2.5 } else { 1.35 };
    let role_size = if compact { 13.0 } else { 15.0 };
    let hover_motion = Anim::new(Curve::tween(
        if motion_allowed() { 0.22 } else { 0.0 },
        Easing::EASE,
    ));
    let em_style = TextStyle::new(greeting_size * 1.25, 600.0)
        .family(Family::Named(
            "Georgia, Times New Roman, Noto Serif, DejaVu Serif, serif",
        ))
        .italic()
        .lh(greeting_size * 1.24)
        .tracking(-greeting_size * 1.25 * 0.06);
    let greeting_line = row()
        .key("welcome-greeting-line")
        .label(greeting.clone())
        .live_region(rune::LiveRegion::Polite)
        .flex_wrap()
        .center()
        .center_y()
        .child(
            star_decoration(greeting_size * 0.4, greeting_size * 0.52, color(WARM))
                .mt(greeting_size * 0.05)
                .mr(greeting_size * 0.4),
        )
        .child(
            text(hello)
                .font(
                    TextStyle::new(greeting_size, 550.0)
                        .lh(greeting_size * 1.24)
                        .tracking(-greeting_size * 0.05),
                )
                .color(color(TEXT)),
        )
        .child(
            col()
                .center()
                .child(text(name).font(em_style).color(color(TEXT)))
                .child(greeting_underline(color(WARM))),
        )
        .child(
            star_decoration(greeting_size * 0.28, greeting_size * 0.35, color(WARM))
                .ml(greeting_size * 0.4)
                .mt(greeting_size * 0.53),
        );
    let mut greeting_block = col()
        .key("welcome-greeting")
        .w_full()
        .items_center()
        .gap(if compact { 14.0 } else { 17.0 });
    if room > 220.0 {
        greeting_block = greeting_block.child(greeting_line);
    }
    greeting_block = greeting_block.child(
        label(role.as_str(), role_size, 400.0, MUTED)
            .font(TextStyle::new(role_size, 400.0).lh(role_size * 1.6))
            .center()
            .max_w(content_width)
            .min_h(if compact { 41.6 } else { 24.0 })
            .wrap_anywhere(),
    );
    let mut flock_row = row().key("welcome-flock").w(flock_width).items_end();
    for (index, (member, file, _)) in WELCOME_TEAM.iter().enumerate() {
        let chosen = index == selected;
        let hovered = motion_allowed() && state.welcome_hover == Some(index);
        let slot = if index == 2 { cell * 1.17 } else { cell };
        let art_size = if index == 2 { slot } else { slot * 0.92 }.min(160.0);
        let art = agent_mark_el(
            state,
            None,
            true,
            Some(*file),
            "live",
            hovered,
            art_size,
            format!("welcome-mark-{index}"),
        )
        .offset(0.0, if hovered { -5.0 } else { 0.0 })
        .offset_motion(hover_motion)
        .hover_scale(if motion_allowed() { 1.05 } else { 1.0 })
        .hover_motion_within(hover_motion, hover_motion);
        let mut art_slot = col().size(art_size, art_size).center().child(art);
        if chosen {
            art_slot = art_slot.child(
                el().size(art_size * 0.15, art_size * 0.15)
                    .a11y_hidden()
                    .shape(rune::Shape::new().view_box(100.0, 100.0).fill_svg(
                        "M0 65H38V73L0 74Z M8 17L14 11L50 41L44 48Z M65 0H74L78 34L69 35Z",
                        color(WARM),
                    ))
                    .absolute(art_size * 0.12, art_size * 0.12),
            );
        }
        let mut caption = row().w_full().center().gap(5.0);
        if chosen {
            caption = caption.child(el().size(5.0, 5.0).radius(2.5).fill(color(WARM)));
        }
        caption = caption.child(
            label(
                *member,
                caption_size,
                if chosen { 600.0 } else { 500.0 },
                if chosen { TEXT } else { MUTED },
            )
            .font(
                TextStyle::new(caption_size, if chosen { 600.0 } else { 500.0 })
                    .lh(caption_size * if compact { 1.25 } else { 1.35 }),
            )
            .max_w(if compact { caption_size * 5.0 } else { slot })
            .min_h(caption_height)
            .shrink()
            .min_w(0.0)
            .wrap_anywhere()
            .center(),
        );
        let button = col()
            .key(format!("welcome-member-{index}"))
            .role("button")
            .label(*member)
            .checked(chosen)
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .w(slot)
            .items_center()
            .on_hover_change(move |s: &mut State, inside: bool, _| {
                if inside {
                    s.welcome_hover = Some(index);
                } else if s.welcome_hover == Some(index) {
                    s.welcome_hover = None;
                }
            })
            .on_press(move |s: &mut State| {
                s.welcome_selected = index;
            })
            .child(art_slot)
            .child(caption);
        flock_row = flock_row.child(button);
    }
    let flock_height = (cell * 1.17).min(160.0) + caption_height;
    let dots_width = (flock_width * 1.34).min(brand_width);
    let flock = col()
        .key("welcome-flock-box")
        .w(brand_width)
        .items_center()
        .child(
            welcome_dots(dots_width, flock_height + 85.0)
                .absolute((brand_width - dots_width) * 0.5, 0.0)
                .offset(0.0, -55.0),
        )
        .child(flock_row);
    col()
        .key("brand")
        .w(brand_width)
        .h(height)
        .items_center()
        .justify_end()
        .gap(18.0)
        .pb(34.0)
        .child(greeting_block)
        .child(flock)
}

fn quick_tasks(width: f32) -> El {
    let tasks: [(&'static Icon, &str, &str, &str); 4] = [
        (
            &icons::SEARCH,
            "gui.brand.compare",
            "Compare products",
            "gui.brand.compare_prompt",
        ),
        (
            &icons::DOCUMENT_CODE,
            "gui.brand.prototype",
            "Build a prototype",
            "gui.brand.prototype_prompt",
        ),
        (
            &icons::LAYERS,
            "gui.brand.design_page",
            "Design a page",
            "gui.brand.design_prompt",
        ),
        (
            &icons::ALERT_CIRCLE,
            "gui.brand.check",
            "Check services",
            "gui.brand.check_prompt",
        ),
    ];
    let compact = width <= PHONE;
    let mut row_el = row()
        .key("quick-tasks")
        .w_full()
        .center()
        .flex_wrap()
        .gap(10.0)
        .pt(11.0);
    for (icon, label_key, fallback, prompt_key) in tasks {
        let caption = shared_word(label_key, fallback);
        let prompt = shared_word(prompt_key, fallback);
        let help = prompt.clone();
        let mut button = row()
            .key(format!("quick-{label_key}"))
            .role("button")
            .label(caption.clone())
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .hover_group()
            .py(9.0)
            .px(if compact { 10.0 } else { 15.0 })
            .gap(8.0)
            .center()
            .radius(24.0)
            .fill(color(PAPER).alpha(0.52))
            .border_sides([1.0; 4], color(RULE))
            .hover_fill(color(PAPER))
            .hover_border(color(WARM))
            .help(help)
            .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                s.append_prompt(&prompt, tx);
            })
            .child(glyph(icon, 16.0, MUTED).group_color(color(GOLD)))
            .child(
                label(caption.as_str(), 13.0, 500.0, MUTED)
                    .font(TextStyle::new(13.0, 500.0).lh(19.5))
                    .group_color(color(GOLD))
                    .shrink()
                    .min_w(0.0)
                    .truncate(),
            );
        if compact {
            button = button.w(((width - 10.0) * 0.5).clamp(0.0, 180.0));
        }
        row_el = row_el.child(button);
    }
    row_el
}

fn live_feather() -> El {
    let animated = motion_allowed();
    let mut feather = el()
        .key("live-feather")
        .size(34.0, 46.0)
        .mr(-4.0)
        .mt(-13.0)
        .mb(-13.0)
        .a11y_hidden();
    let ink = Tone::fixed(0xe8edf2);
    let streaks: [(f32, f32, f64, f32); 3] = [
        (2.0, 2.5, 2.6, 0.32),
        (13.0, 4.0, 2.9, 0.48),
        (23.0, 3.0, 3.2, 0.4),
    ];
    for (index, (from_x, width, period, tilt)) in streaks.into_iter().enumerate() {
        let start_y = 2.0 + index as f32 * 9.0;
        let mut piece = el()
            .key(format!("live-feather-{index}"))
            .absolute(from_x, start_y)
            .size(width, 9.0)
            .radius(width / 2.0)
            .fill(color(ink));
        if animated {
            // Slide offsets are fractions of this particle's size.
            piece = piece.looping(LoopSpec::slide(
                period,
                [0.0, 0.0],
                [5.0 / width, 16.0 / 9.0],
            ));
        }
        piece = piece.rotate(tilt);
        feather = feather.child(piece);
    }
    feather
}

fn live_meter(state: &State, narrow: bool) -> El {
    let waiting = !state.running && state.waiting_for_subagents();
    let retry = state.transient_status();
    let (shown_text, accessible) = if let Some(status) = retry {
        (status.to_owned(), status.to_owned())
    } else if waiting {
        let word = shared_word("gui.live.waiting_subagents", "Waiting");
        (word.clone(), word)
    } else {
        let started = state.turn_started.unwrap_or(state.clock_s);
        let elapsed_ms = ((state.clock_s - started).max(0.0) * 1000.0) as u64;
        let (verb, clock) = crate::app::live_status(state.turn_verb_seed, elapsed_ms);
        let shown = format!("{verb} \u{00b7} {clock}");
        let accessible = crate::i18n::shared_fill("gui.live.busy", &[("t", &clock)]);
        (shown, accessible)
    };
    let mut line = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .child(live_feather())
        .child(
            text(shown_text)
                .font(TextStyle::new(11.0, 500.0).mono().lh(18.0))
                .color(color(MUTED))
                .w(if retry.is_some() {
                    if narrow { 220.0 } else { 300.0 }
                } else {
                    125.0
                })
                .shrink()
                .truncate(),
        );
    if let Some(orbs) = subagent_orbs(state, &state.subagent_orbs()) {
        line = line.child(orbs);
    }
    col()
        .key("live-meter")
        .role("status")
        .label(accessible)
        .w_full()
        .max_w(COLUMN)
        .items_center()
        .mb(5.0)
        .child(line)
}

/// The words a thought wears: live with its clock, or done with its span.
fn thinking_label(entry: &crate::app::Entry, now: f64) -> String {
    if entry.think_live {
        let word = shared_word("gui.think.live", "Thinking\u{2026}");
        let elapsed = ((now - entry.think_started).max(0.0) * 1000.0) as u64;
        if elapsed >= 1000 {
            return format!("{word} ({})", crate::app::format_duration(elapsed));
        }
        return word;
    }
    let word = shared_word("gui.think.label", "Thought");
    match entry.think_ms {
        Some(ms) if ms >= 1000 => {
            let duration = crate::app::format_duration(ms);
            shared_fill(
                "gui.transcript.think_done",
                "{label} for {t}",
                &[("label", &word), ("t", &duration)],
            )
        }
        _ => word,
    }
}

/// The assistant's thought, as the transcript shows it: a quiet card above the
/// reply it belongs to.
fn thinking_entry_card(state: &State, entry: &crate::app::Entry) -> El {
    let label_text = thinking_label(entry, state.clock_s);
    col().w_full().gap(6.0).child(
        col()
            .w_full()
            .max_w(COLUMN)
            .padding(10.0)
            .radius(8.0)
            .fill(color(RAISED))
            .border_sides([1.0; 4], color(RULE))
            .child(
                label(label_text.as_str(), 11.0, 600.0, MUTED)
                    .key(format!("think-label-{}", entry.id)),
            )
            .child(
                label(entry.text.as_str(), 12.0, 450.0, MUTED)
                    .wrap_anywhere()
                    .selectable(true),
            ),
    )
}

/// The exit code of a command, as the small chip the web client draws
/// under its output: green when the command succeeded, muted when it did
/// not.
fn exit_chip(id: u64, code: i64) -> El {
    let text = crate::i18n::shared_fill("gui.dtl.exit", &[("n", &code.to_string())]);
    let ink = if code == 0 { GREEN } else { MUTED };
    row()
        .key(format!("tool-call-exit-{id}"))
        .self_start()
        .h(18.0)
        .px(6.0)
        .center()
        .radius(8.0)
        .fill(color(if code == 0 { SUCCESS_BG } else { RAISED }))
        .child(label(text, 10.5, 600.0, ink))
}

/// How a long name reads on a chip: short enough for one line.
fn short_tail(text: &str) -> String {
    if text.chars().count() > 48 {
        let head: String = text.chars().take(47).collect();
        format!("{head}\u{2026}")
    } else {
        text.to_owned()
    }
}

/// How an address reads on a chip: without its scheme, and short
/// enough for one line.
fn short_address(url: &str) -> String {
    let shown = url
        .trim_start_matches("https://")
        .trim_start_matches("http://");
    short_tail(shown)
}

/// The address a call read, as the link the web client draws under its
/// output: pressable, and it opens where it points.
fn link_chip(id: u64, url: &str) -> El {
    let address = url.to_owned();
    let shown = short_address(url);
    row()
        .key(format!("tool-call-link-{id}"))
        .role("button")
        .label(url)
        .focusable(true)
        .self_start()
        .h(18.0)
        .px(6.0)
        .center()
        .radius(PATH_R)
        .fill(color(LINK).alpha(0.10))
        .child(label(shown.as_str(), 10.5, 600.0, LINK))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_page(&address, tx))
}

/// The addresses a tool's output names, drawn as the links the web client
/// draws inside the output: each one opens where it points.
fn url_chips(id: u64, urls: &[String]) -> El {
    let mut line = row().w_full().gap(6.0);
    for (index, url) in urls.iter().take(3).enumerate() {
        let address = url.clone();
        let shown = short_address(url);
        line = line.child(
            row()
                .key(format!("tool-call-url-{id}-{index}"))
                .role("button")
                .label(url.as_str())
                .focusable(true)
                .self_start()
                .h(18.0)
                .px(6.0)
                .center()
                .radius(PATH_R)
                .fill(color(LINK).alpha(0.10))
                .child(label(shown.as_str(), 10.5, 600.0, LINK))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_page(&address, tx)),
        );
    }
    line
}

/// The passages a call read, as the numbered citations the web client
/// draws: each one opens the document the passage came from.
fn citation_chips(id: u64, citations: &[crate::app::Citation]) -> El {
    let mut line = row().w_full().gap(6.0);
    for (index, citation) in citations.iter().take(4).enumerate() {
        let cite = citation.clone();
        let mut said = format!("[{}] {}", index + 1, citation.source);
        if let Some(page) = citation.page {
            let template =
                crate::i18n::shared("gui.dtl.cite_page").unwrap_or_else(|| "p. {n}".to_owned());
            said.push(' ');
            said.push_str(&template.replace("{n}", &page.to_string()));
        }
        line = line.child(
            row()
                .key(format!("tool-call-cite-{id}-{index}"))
                .role("button")
                .label(said.as_str())
                .focusable(true)
                .self_start()
                .h(18.0)
                .px(6.0)
                .center()
                .radius(PATH_R)
                .fill(color(LINK).alpha(0.10))
                .child(label(said.as_str(), 10.5, 600.0, LINK))
                .on_press(move |s: &mut State| s.open_citation(&cite)),
        );
    }
    line
}

/// The files a tool's output names, drawn as the chips the web client
/// draws inside the output: each one opens the file it names.
fn file_chips(id: u64, paths: &[String]) -> El {
    let mut line = row().w_full().gap(6.0);
    for (index, path) in paths.iter().take(3).enumerate() {
        let target = path.clone();
        let shown = short_tail(path);
        line = line.child(
            row()
                .key(format!("tool-call-file-{id}-{index}"))
                .role("button")
                .label(path.as_str())
                .focusable(true)
                .self_start()
                .h(18.0)
                .px(6.0)
                .center()
                .radius(PATH_R)
                .fill(color(LINK).alpha(0.10))
                .child(label(shown.as_str(), 10.5, 600.0, LINK))
                .on_press(move |s: &mut State| s.desk_open_path(&target)),
        );
    }
    line
}

/// One picture a tool call made: the file the host drew, or the name of
/// the file while it is on its way. A picture that is there opens on its
/// own when it is pressed.
fn tool_picture(state: &State, id: u64, path: &str, batch: bool) -> El {
    let name = path.rsplit('/').next().unwrap_or(path).to_owned();
    let key = format!("tool-call-image-{id}-{name}");
    match state.pictures.get(path) {
        Some(pixels) => {
            let opened = pixels.clone();
            let shown = name.clone();
            let (pixel_w, pixel_h) = pixels.size();
            let ratio = if pixel_h > 0 {
                pixel_w as f32 / pixel_h as f32
            } else {
                4.0 / 3.0
            };
            let max_height = if batch { 160.0 } else { 260.0 };
            let width = (pixel_w as f32).min(max_height * ratio).max(1.0);
            let height = (width / ratio).max(1.0);
            let open_label = shared_fill("gui.img.open", "Open {name}", &[("name", name.as_str())]);
            el().key(key)
                .label(open_label.as_str())
                .help(open_label)
                .role("button")
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .size(width, height)
                .radius(IMAGE_R)
                .fill(color(RAISED))
                .border_sides([1.0; 4], color(LINE))
                .pixels_fit(pixels, SurfaceFit::Fit)
                .on_press(move |s: &mut State| {
                    s.open_lightbox(opened.clone(), shown.clone());
                })
        }
        None => row()
            .key(key)
            .label(name.as_str())
            .h(28.0)
            .px(10.0)
            .center()
            .radius(IMAGE_R)
            .fill(color(RAISED))
            .border_sides([1.0; 4], color(LINE))
            .child(label(name.as_str(), 11.5, 500.0, MUTED)),
    }
}

/// A heading inside a detail: what the words below it are.
fn detail_head(key: &str) -> El {
    let word = crate::i18n::shared(key).unwrap_or_default();
    label(word.as_str(), 10.5, 600.0, MUTED)
}

fn tool_verb_el(call: &crate::app::ToolCall, ink: Tone) -> Vec<El> {
    let word = |value: String| {
        text(value)
            .font(TextStyle::new(FS_BODY, 400.0).lh(22.0))
            .color(color(ink))
            .shrink()
            .truncate()
            .group_color(color(TEXT))
    };
    if let Some(verb) = crate::app::tool_verb(&call.name) {
        return vec![word(verb)];
    }
    let (server, bare) = crate::app::split_mcp_name(&call.name);
    let mut parts = Vec::new();
    if let Some(server) = server {
        parts.push(
            text(format!("[{server}]"))
                .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
                .color(color(FAINT))
                .shrink()
                .truncate(),
        );
    }
    if !bare.is_empty() {
        parts.push(word(bare.replace('_', " ")));
    }
    parts
}

/// A tool call in the transcript: one quiet line per call, with the detail
/// the reader asked for hanging under it.
fn tool_entry_card(state: &State, entry: &crate::app::Entry, copied: bool) -> El {
    let Some(call) = &entry.tool else {
        return tool_text_card(&entry.text);
    };
    let id = entry.id;
    let (output, exit_code) = crate::app::split_exit_code(&call.preview);
    let has_detail = call.delegation.is_some()
        || !call.diff.is_empty()
        || !call.preview.is_empty()
        || !call.changes.is_empty()
        || call.question.is_some()
        || call.media.is_some()
        || call.url.is_some()
        || !call.citations.is_empty();
    let open = state.tool_open.contains(&id);
    let added: u64 = call.changes.iter().map(|change| change.added).sum();
    let removed: u64 = call.changes.iter().map(|change| change.removed).sum();
    let verb_text = crate::app::tool_verb(&call.name)
        .or_else(|| {
            let (_, bare) = crate::app::split_mcp_name(&call.name);
            (!bare.is_empty()).then(|| bare.replace('_', " "))
        })
        .unwrap_or_else(|| call.name.clone());
    let summary = if call.label.trim().is_empty() {
        verb_text
    } else {
        format!("{verb_text} {}", call.label)
    };
    let mut row_el = row()
        .key(format!("tool-call-detail-{id}"))
        .label(summary.as_str())
        .w_full()
        .min_w(0.0)
        .center_y()
        .gap(4.0)
        .py(2.0)
        .hit()
        .hover_group()
        .hover_motion_within(hover_fade(), hover_fade())
        .child(glyph(tool_call_icon(&call.name, call.ok), 14.0, CHAT_QUIET));
    for part in tool_verb_el(call, CHAT_QUIET) {
        row_el = row_el.child(part);
    }
    if !call.label.trim().is_empty() {
        row_el = row_el.child(
            text(call.label.clone())
                .font(TextStyle::new(FS_BODY, 400.0).lh(22.0))
                .color(color(CHAT_QUIET))
                .grow(1.0)
                .min_w(0.0)
                .shrink()
                .truncate()
                .group_color(color(TEXT)),
        );
    } else {
        row_el = row_el.child(el().grow(1.0));
    }
    if let Some(outcome) = call.ask_user_outcome {
        if let Some(word) = crate::i18n::shared(&format!("gui.qa.{outcome}")) {
            row_el = row_el.child(label(word.as_str(), 12.0, 450.0, MUTED).truncate());
        }
    }
    if !call.ok {
        row_el = row_el.child(
            text(shared_word("gui.fail", "Failed"))
                .font(TextStyle::new(13.5, 500.0).lh(18.0))
                .color(color(CHAT_DANGER))
                .shrink(),
        );
        let said = crate::app::first_error_line(&output, 80);
        if !said.is_empty() {
            row_el = row_el.child(
                label(said.as_str(), 12.5, 450.0, CHAT_DANGER)
                    .shrink()
                    .truncate(),
            );
        }
    }
    if added > 0 {
        row_el = row_el.child(mono_label(format!("+{added}"), 10.5, 450.0, GREEN));
    }
    if removed > 0 {
        row_el = row_el.child(mono_label(format!("-{removed}"), 10.5, 450.0, ERROR));
    }
    if has_detail {
        row_el = row_el.child(
            glyph(&icons::CHEVRON_DOWN, 14.0, FAINT)
                .icon_rotation(if open {
                    0.0
                } else {
                    -std::f32::consts::FRAC_PI_2
                })
                .shrink(),
        );
        row_el = row_el
            .role("button")
            .focusable(true)
            .press_on_return()
            .checked(open)
            .on_press({
                let spawn = call.delegation.as_ref().is_some_and(|d| d.kind == "spawn");
                move |s: &mut State| {
                    s.toggle_tool_detail(id);
                    if spawn && s.tool_open.contains(&id) {
                        s.read_delegations(false);
                    }
                }
            });
    }
    let mut card = col().w_full().max_w(COLUMN).gap(6.0).child(row_el);
    if open {
        if let Some(target) = &call.delegation
            && !state.reads_imported()
        {
            card = card.child(task_desk::transcript_link(state, id, target, &call.label));
        }
        let said = if call.preview.is_empty() {
            call.diff.clone()
        } else {
            call.preview.clone()
        };
        let plain = shared_word("gui.dtl.plain", "Output");
        let mut title = if call.label.trim().is_empty() {
            plain.clone()
        } else {
            call.label.clone()
        };
        if call.via
            && call.media.is_none()
            && !matches!(
                call.name.as_str(),
                "ask_user" | "edit_file" | "write_file" | "exec" | "knowledge_search" | "web_fetch"
            )
        {
            let via = shared_word("gui.dtl.via", "Via tool_call");
            title = if title == plain {
                via
            } else {
                format!("{via} \u{b7} {title}")
            };
        }
        let mut head = row()
            .w_full()
            .center_y()
            .gap(9.0)
            .px(11.0)
            .py(7.0)
            .fill(color(PANEL))
            .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE));
        if let Some(path) = call.path.as_deref().filter(|path| !path.is_empty()) {
            let open_path = path.to_owned();
            head = head.child(
                row()
                    .key(format!("tool-call-path-{id}"))
                    .role("button")
                    .label(path)
                    .help(path)
                    .focusable(true)
                    .grow(1.0)
                    .min_w(0.0)
                    .on_press(move |s: &mut State| s.desk_open_path(&open_path))
                    .child(
                        text(title.clone())
                            .font(TextStyle::new(11.5, 500.0).mono().lh(18.0))
                            .color(color(TEXT))
                            .truncate(),
                    ),
            );
        } else {
            head = head.child(
                text(title.clone())
                    .font(TextStyle::new(11.5, 500.0).mono().lh(18.0))
                    .color(color(TEXT))
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate(),
            );
        }
        if added > 0 {
            head = head.child(mono_label(format!("+{added}"), 10.5, 450.0, GREEN));
        }
        if removed > 0 {
            head = head.child(mono_label(format!("-{removed}"), 10.5, 450.0, ERROR));
        }
        if !said.is_empty() {
            head = head.child(answer_copy_button(id, "tool-call-copy", said, copied));
        }
        let mut content = col()
            .w_full()
            .gap(8.0)
            .px(11.0)
            .py(9.0)
            .max_h(300.0)
            .scroll(ScrollSpec::default());
        if let Some(question) = &call.question {
            content = content.child(detail_head("gui.qa.q"));
            content = content.child(
                text(question.clone())
                    .font(TextStyle::new(11.5, 450.0).mono().lh(19.5))
                    .color(color(TEXT))
                    .wrap_anywhere()
                    .selectable(true),
            );
        }
        if call.diff.is_empty() {
            for change in &call.changes {
                let mut facts = row().w_full().gap(8.0).center_y();
                facts = facts.child(
                    text(crate::app::short_path(&change.path))
                        .font(TextStyle::new(11.0, 450.0).mono().lh(17.0))
                        .color(color(MUTED))
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                );
                if change.added > 0 {
                    facts =
                        facts.child(mono_label(format!("+{}", change.added), 10.5, 450.0, GREEN));
                }
                if change.removed > 0 {
                    facts = facts.child(mono_label(
                        format!("-{}", change.removed),
                        10.5,
                        450.0,
                        ERROR,
                    ));
                }
                content = content.child(facts);
            }
        } else {
            content = content.child(structured_diff(
                state,
                call.hunk.as_slice(),
                &call.diff,
                120,
                &format!("tool-{id}"),
                false,
            ));
        }
        if let Some(media) = &call.media {
            let batch = media.images.len() > 1;
            let mut shots = row().w_full().gap(8.0).flex_wrap();
            for path in &media.images {
                shots = shots.child(tool_picture(state, id, path, batch));
            }
            content = content.child(shots);
        }
        if let Some(url) = &call.url {
            content = content.child(link_chip(id, url));
        }
        if !call.citations.is_empty() {
            content = content.child(citation_chips(id, &call.citations));
        }
        let lines: Vec<&str> = output.lines().collect();
        let over = lines.len().saturating_sub(80);
        let mut shown = lines
            .iter()
            .take(80)
            .copied()
            .collect::<Vec<_>>()
            .join("\n");
        if call.truncated {
            shown.push('\u{2026}');
        }
        if !shown.is_empty() && call.media.as_ref().is_none_or(|media| media.says_more) {
            if call.question.is_some() {
                content = content.child(detail_head("gui.dtl.output"));
            }
            content = content.child(
                text(shown.clone())
                    .font(TextStyle::new(11.5, 450.0).mono().lh(19.5))
                    .color(color(MUTED))
                    .wrap_anywhere()
                    .selectable(true),
            );
            if over > 0 {
                content = content.child(label(format!("\u{2026} +{over}"), 11.0, 450.0, FAINT));
            }
        }
        let addresses = crate::app::urls_in(&shown);
        if !addresses.is_empty() {
            content = content.child(url_chips(id, &addresses));
        }
        let files = crate::app::paths_in(&shown);
        if !files.is_empty() {
            content = content.child(file_chips(id, &files));
        }
        if let Some(code) = exit_code {
            content = content.child(exit_chip(id, code));
        }
        card = card.child(
            col()
                .w_full()
                .radius(10.0)
                .fill(color(INK))
                .border_sides([1.0; 4], color(LINE))
                .clip_rounded(10.0)
                .child(head)
                .child(content),
        );
    }
    card
}

/// A tool call the client has no structure for: its text as it came.
fn tool_text_card(body_text: &str) -> El {
    let mut body = col().w_full().gap(1.0);
    for line in body_text.lines().take(30) {
        body = body.child(
            text(line.to_owned())
                .font(TextStyle::new(11.5, 450.0).mono().lh(17.0))
                .color(color(TEXT))
                .wrap_anywhere()
                .selectable(true),
        );
    }
    col().w_full().gap(6.0).child(
        col()
            .w_full()
            .max_w(COLUMN)
            .padding(10.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(label("Tool", 11.0, 600.0, MUTED))
            .child(body),
    )
}

/// A file's extension, the letters its mark carries.
fn file_extension(name: &str) -> String {
    let extension = name.rsplit('.').next().unwrap_or_default();
    if extension == name {
        return String::new();
    }
    extension.to_lowercase()
}

/// The colour a file's mark wears: the one its type carries, the way the React
/// transcript tells a deck from a sheet.
fn file_mark_tone(extension: &str) -> Tone {
    match extension {
        "ppt" | "pptx" | "key" | "pdf" => Tone::fixed(0xc93f3f),
        "html" | "htm" | "doc" | "docx" => Tone::fixed(0x497ce0),
        "xls" | "xlsx" | "csv" => Tone::fixed(0x23904e),
        _ => Tone::fixed(0x677692),
    }
}

/// A delegated run's result, re-entering the conversation: who sent it, what
/// it was asked to do, how it went and what it said.
/// The word a delivery carries, read from the shared catalogue so the
/// reader gets it in their own language.
fn delivery_word(key: &str) -> String {
    crate::i18n::shared(key).unwrap_or_else(|| match key {
        "gui.deleg.delivered" => "Finished".to_owned(),
        "gui.deleg.delivered_err" => "Failed".to_owned(),
        "gui.deleg.delivered_exception" => "Waiting on a decision".to_owned(),
        "gui.deleg.dlv_notice" => "Still running".to_owned(),
        "gui.deleg.dlv_stopped" => "Stopped".to_owned(),
        "gui.deleg.dlv_partial" => "Partly done".to_owned(),
        _ => String::new(),
    })
}

/// How a graph's nodes went, one cell each: the ones that finished, the
/// ones that failed, and the ones that never ran. Past a handful of cells
/// the words alone say it.
fn graph_bar(counts: &crate::app::GraphCounts) -> El {
    let mut bar = row().gap(3.0);
    for index in 0..counts.total.min(16) {
        let tone = if index < counts.done {
            GREEN
        } else if index < counts.done + counts.failed {
            ERROR
        } else {
            MUTED
        };
        bar = bar.child(el().size(7.0, 7.0).radius(2.0).fill(color(tone)));
    }
    bar
}

/// The words that count a graph's nodes: how many are done, and how many
/// are not.
fn graph_words(counts: &crate::app::GraphCounts) -> Option<String> {
    let done = counts.done.to_string();
    let total = counts.total.to_string();
    let failed = counts.failed.to_string();
    let stopped = counts.cancelled.to_string();
    let skipped = counts.skipped.to_string();
    let mut words: Vec<String> = Vec::new();
    if let Some(word) = crate::i18n::shared("gui.deleg.dag_done") {
        words.push(crate::i18n::fill(&word, &[("ok", &done), ("n", &total)]));
    }
    if counts.failed > 0 {
        if let Some(word) = crate::i18n::shared("gui.deleg.dag_bad") {
            words.push(crate::i18n::fill(&word, &[("n", &failed)]));
        }
    }
    if counts.cancelled > 0 {
        if let Some(word) = crate::i18n::shared("gui.deleg.dag_stopped") {
            words.push(crate::i18n::fill(&word, &[("n", &stopped)]));
        }
    }
    if counts.skipped > 0 {
        if let Some(word) = crate::i18n::shared("gui.deleg.dag_skip") {
            words.push(crate::i18n::fill(&word, &[("n", &skipped)]));
        }
    }
    if words.is_empty() {
        return None;
    }
    Some(words.join(" \u{b7} "))
}

/// The name of a result: the run it came from, which the reader can
/// open from the card the way the web client opens it.
fn delivery_title(entry: &crate::app::Entry, delivery: &crate::app::Delivery) -> El {
    let title = delivery.label.clone();
    let dag = delivery.kind == "dag";
    let target = if dag {
        &delivery.run_id
    } else {
        &delivery.node_id
    };
    let Some(id) = target.clone().filter(|id| !id.is_empty()) else {
        return label(title.as_str(), 13.0, 650.0, TEXT).wrap_anywhere();
    };
    row()
        .key(format!("delivery-open-{}", entry.id))
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .w_full()
        .on_press(move |s: &mut State| {
            if dag {
                s.open_task("dag", &id);
            } else {
                s.open_task("spawn", &id);
            }
        })
        .child(label(title.as_str(), 13.0, 650.0, TEXT).wrap_anywhere())
}

/// The nodes of a graph, one row each: the name a node ran under, the
/// state it ended in, and what it said.
fn receipt_rows(nodes: &[crate::app::ReceiptNode]) -> El {
    let mut table = col().w_full().gap(4.0);
    for node in nodes {
        let state = match node.status.as_str() {
            "completed" => GREEN,
            "failed" | "interrupted" => ERROR,
            _ => MUTED,
        };
        let said = node.why.clone().unwrap_or_else(|| node.output.clone());
        table = table.child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(
                    label(node.name.as_str(), 11.5, 600.0, TEXT)
                        .w(150.0)
                        .truncate(),
                )
                .child(
                    label(node.status.as_str(), 11.0, 600.0, state)
                        .w(88.0)
                        .truncate(),
                )
                .child(
                    label(said.as_str(), 11.0, 450.0, MUTED)
                        .grow(1.0)
                        .shrink()
                        .truncate(),
                ),
        );
    }
    table
}

fn delivered_entry_card(entry: &crate::app::Entry, open: bool) -> El {
    let Some(delivery) = entry.delivery.as_ref() else {
        return col()
            .w_full()
            .child(label(entry.text.as_str(), 12.0, 450.0, MUTED));
    };
    // A graph's own status says only that the run came back, so the tally
    // it ends with is what says how it went: without it every failed graph
    // would read as finished.
    let counts = if delivery.kind == "dag" {
        crate::app::dag_counts(&delivery.body)
    } else {
        None
    };
    let (verdict_key, ink) = match delivery.status.as_str() {
        "error" => ("gui.deleg.delivered_err", ERROR),
        "exception" => ("gui.deleg.delivered_exception", GOLD),
        "notice" => ("gui.deleg.dlv_notice", MUTED),
        "cancelled" => ("gui.deleg.dlv_stopped", MUTED),
        _ => match counts {
            Some(counts) => {
                if counts.cancelled > 0 && counts.failed == 0 {
                    ("gui.deleg.dlv_stopped", MUTED)
                } else if counts.failed > 0 && counts.done == 0 {
                    ("gui.deleg.delivered_err", ERROR)
                } else if counts.failed > 0 {
                    ("gui.deleg.dlv_partial", GOLD)
                } else {
                    ("gui.deleg.delivered", GREEN)
                }
            }
            None => ("gui.deleg.delivered", GREEN),
        },
    };
    let verdict = delivery_word(verdict_key);
    let who = if delivery.kind == "dag" {
        shared_word("gui.deleg.dag_title", "Task graph")
    } else {
        delivery
            .agent
            .as_deref()
            .filter(|agent| !agent.trim().is_empty())
            .unwrap_or("")
            .to_owned()
    };
    let from_word = if who.is_empty() {
        shared_word("gui.deleg.from_subagent", "From a subagent")
    } else {
        shared_fill("gui.deleg.from", "From {who}", &[("who", &who)])
    };
    let from = label(from_word.as_str(), 12.0, 600.0, GOLD);
    let mut card = col()
        .w_full()
        .max_w_frac(BUBBLE_MAX)
        .padding(12.0)
        .gap(7.0)
        .items_start()
        .radius(CARD_R);
    card = auto_bubble(card)
        .child(
            row()
                .gap(7.0)
                .center_y()
                .child(glyph(&icons::AGENTS, 13.0, GOLD))
                .child(from),
        )
        .child(delivery_title(entry, delivery));
    // The row that says how it went: the word, and for a graph the cells of
    // its nodes and the words that count them.
    let mut verdict_row = row()
        .w_full()
        .flex_wrap()
        .gap(7.0)
        .center_y()
        .child(col().size(7.0, 7.0).radius(3.5).fill(color(ink)))
        .child(label(verdict.as_str(), 12.0, 550.0, ink));
    if let Some(counts) = counts {
        verdict_row = verdict_row.child(graph_bar(&counts));
        if let Some(words) = graph_words(&counts) {
            verdict_row = verdict_row.child(label(words.as_str(), 11.5, 500.0, MUTED));
        }
    }
    card = card.child(verdict_row);
    if !delivery.body.trim().is_empty() {
        let id = entry.id;
        let toggle = if open {
            shared_word("gui.deleg.body_hide", "Collapse")
        } else {
            shared_word("gui.deleg.body", "What came back")
        };
        let toggle_aria = shared_word(
            "gui.deleg.body_aria",
            "Show what the delegated run delivered",
        );
        card = card.child(
            row()
                .key(format!("delivery-toggle-{id}"))
                .role("button")
                .label(toggle_aria)
                .focusable(true)
                .h(22.0)
                .px(7.0)
                .gap(5.0)
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::CHEVRON_DOWN, 12.0, MUTED))
                .child(label(toggle, 11.0, 550.0, MUTED))
                .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
                    s.toggle_delivery(id);
                }),
        );
        if open {
            let cap = shared_word("gui.deleg.body_cap", "What entered this turn");
            let mut body_col = col()
                .key(format!("delivery-body-{id}"))
                .role("region")
                .label(cap)
                .w_full()
                .gap(4.0);
            // A graph's receipt is a table of the nodes it ran, not a wall of
            // machine lines: the web client reads it that way.
            let receipt = if delivery.kind == "dag" {
                crate::app::graph_receipt(&delivery.body)
            } else {
                None
            };
            match receipt {
                Some(receipt) => {
                    body_col = body_col.child(receipt_rows(&receipt.nodes));
                    if let Some(dir) = &receipt.run_dir {
                        body_col =
                            body_col.child(label(dir.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
                    }
                    if !receipt.said.is_empty() {
                        body_col = body_col.child(
                            label(receipt.said.as_str(), 12.0, 500.0, MUTED).wrap_anywhere(),
                        );
                    }
                }
                None => {
                    body_col = body_col
                        .child(label(delivery.body.as_str(), 12.0, 500.0, MUTED).wrap_anywhere())
                }
            }
            if delivery.truncated {
                body_col = body_col.child(label(
                    shared_word(
                        "gui.deleg.body_truncated",
                        "Showing the first 20,000 characters. Open the run to read the full output.",
                    )
                    .as_str(),
                    11.5,
                    450.0,
                    MUTED,
                ));
            }
            card = card.child(body_col);
        }
    }
    col().w_full().items_end().gap(7.0).child(card)
}

/// A note the runtime wrote in place of the model's answer: what it
/// decided, and whatever it had to say about it.
/// The first line of a long detail, cut to `cap` characters: the line that
/// reads as an error when one does, and the first line otherwise.
fn notice_brief(detail: &str, cap: usize) -> String {
    let lines: Vec<&str> = detail
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    let hit = lines.iter().find(|line| {
        let lower = line.to_lowercase();
        [
            "error",
            "failed",
            "traceback",
            "could not",
            "denied",
            "exception",
        ]
        .iter()
        .any(|word| lower.contains(word))
    });
    let line = hit
        .copied()
        .or_else(|| lines.first().copied())
        .unwrap_or("");
    let trimmed = line
        .trim()
        .trim_start_matches('[')
        .trim_end_matches(']')
        .trim();
    if trimmed.chars().count() > cap {
        let mut out: String = trimmed.chars().take(cap.saturating_sub(1)).collect();
        out.push('\u{2026}');
        out
    } else {
        trimmed.to_owned()
    }
}

fn notice_entry_card(state: &State, entry: &crate::app::Entry) -> El {
    let detail = entry
        .notice
        .as_ref()
        .map(|notice| notice.detail.as_str())
        .unwrap_or_default();
    let whole = detail.trim();
    let brief = if whole.is_empty() {
        String::new()
    } else {
        notice_brief(whole, 140)
    };
    let more = !whole.is_empty() && brief != whole;
    let open = state.notice_open.contains(&entry.id);
    let shown = if brief.is_empty() {
        entry.text.clone()
    } else {
        dotted(&entry.text, &brief)
    };
    let mut card = col()
        .w_full()
        .max_w(COLUMN)
        .padding(10.0)
        .gap(6.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .key(format!("notice-{}", entry.id))
                .gap(8.0)
                .center_y()
                .child(glyph(&icons::INFO, 13.0, MUTED))
                .child(
                    label(shown.as_str(), 12.0, 500.0, MUTED)
                        .grow(1.0)
                        .wrap_anywhere(),
                ),
        );
    if more {
        let id = entry.id;
        let quiet = entry
            .notice
            .as_ref()
            .is_some_and(|notice| notice.kind == "local");
        let word = if open {
            shared_word("gui.transcript.error_collapse", "Hide")
        } else if quiet {
            shared_word("gui.transcript.notice_expand", "Show details")
        } else {
            shared_word("gui.transcript.error_expand", "Show full error")
        };
        card = card.child(caption_button(
            &format!("notice-more-{id}"),
            word.as_str(),
            true,
            move |s: &mut State| s.toggle_notice(id),
        ));
        if open {
            card = card.child(
                text(whole.to_owned())
                    .font(TextStyle::new(11.5, 450.0).mono().lh(17.0))
                    .color(color(MUTED))
                    .wrap_anywhere()
                    .selectable(true),
            );
        }
    }
    let id = entry.id;
    col().w_full().gap(6.0).child(card).on_secondary_press(
        move |s: &mut State, point: rune::PointerPress, _tx: &mut rune::Tx| {
            s.open_ctx_menu(id, point.x, point.y);
        },
    )
}

/// The chip over a turn the runtime opened: what opened it, and for a
/// schedule the expression that fired it.
/// The name a runtime origin wears on the chip, and on the card of a turn
/// the runtime opened.
fn runtime_origin_title(origin: &str) -> &str {
    match origin {
        "cron" => "Scheduled",
        "heartbeat" => "Heartbeat",
        "sentinel" => "Sentinel",
        "subagent" => "Sub-agent report",
        "dispatch" => "From Raven",
        other => other,
    }
}

fn runtime_chip(state: &State, turn: &crate::app::RuntimeTurn) -> El {
    let key = format!("gui.deleg.by_{}", turn.origin);
    let title =
        crate::i18n::shared(&key).unwrap_or_else(|| runtime_origin_title(&turn.origin).to_owned());
    let label_text = if turn.note.trim().is_empty() {
        title
    } else {
        dotted(&title, turn.note.trim())
    };
    let icon = if turn.origin == "dispatch" {
        agent_mark_el(
            state,
            None,
            true,
            Some("Raven"),
            "still",
            false,
            13.0,
            format!("runtime-mark-{}", turn.id),
        )
    } else {
        rune::icon(&icons::CLOCK, 12.0).color(color(AMBER))
    };
    row()
        .key(format!("runtime-chip-{}", turn.id))
        .w_fit()
        .max_w_full()
        .gap(6.0)
        .center_y()
        .px(9.0)
        .py(3.0)
        .radius(8.0)
        .fill(color(RAISED))
        .child(icon)
        .child(
            text(label_text)
                .font(TextStyle::new(12.0, 500.0).lh(18.0))
                .color(color(MUTED)),
        )
}

fn model_chip_label(state: &State) -> String {
    let current = current_model_id(state);
    if !current.is_empty() {
        if let Some(options) = &state.models {
            let slug = current_provider_slug(state);
            let short = current.rsplit('/').next().unwrap_or(&current);
            let found = options
                .providers
                .iter()
                .find(|provider| {
                    !slug.is_empty()
                        && provider.slug == slug
                        && (provider
                            .models
                            .iter()
                            .any(|model| model == &current || model == short)
                            || provider
                                .configured_models
                                .iter()
                                .any(|model| model_same(provider, model, &current)))
                })
                .or_else(|| {
                    options.providers.iter().find(|provider| {
                        provider
                            .models
                            .iter()
                            .any(|model| model_same(provider, model, &current))
                            || provider
                                .configured_models
                                .iter()
                                .any(|model| model_same(provider, model, &current))
                    })
                });
            if let Some(provider) = found
                && let Some(label) = provider
                    .model_labels
                    .iter()
                    .find(|(id, _)| model_same(provider, id, &current))
                    .map(|(_, facts)| facts.label.trim())
                    .filter(|label| !label.is_empty())
            {
                return label.to_owned();
            }
        }
        return current.rsplit('/').next().unwrap_or(&current).to_owned();
    }
    if state.model_busy {
        shared_word("gui.model.loading", "Loading model...")
    } else if state.catalogue_failed() {
        shared_word("gui.model.load_failed", "Model unavailable")
    } else {
        shared_word("gui.model.choose", "Choose a model")
    }
}

fn tier_label(option: &crate::protocol::SessionModeOption) -> String {
    let builtin = matches!(option.id.as_str(), "medium" | "high" | "max");
    if !builtin && let Some(name) = option.name.as_deref().filter(|name| !name.is_empty()) {
        return name.to_owned();
    }
    crate::app::mode_name(&option.id)
}

fn effort_label(id: &str) -> String {
    crate::app::effort_name(id)
}

fn queue_icon_button(
    key: &str,
    icon: &'static Icon,
    title: &str,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .help(title)
        .focusable(true)
        .hover_group()
        .size(22.0, 22.0)
        .center()
        .radius(5.0)
        .hover_fill(color(RAISED))
        .child(
            rune::icon(icon, 13.0)
                .color(color(FAINT))
                .group_color(color(CHAT_INK)),
        )
        .on_press(action)
}

fn queued_rows(state: &State) -> Option<El> {
    let session = state.selected.as_ref().map(|entry| entry.id.as_str());
    let queue = state.queued_for(session);
    if queue.is_empty() {
        return None;
    }
    let edit_title = shared_word("gui.q.edit", "Edit");
    let remove_title = shared_word("gui.q.remove", "Remove");
    let mut list = col()
        .key("queued-messages")
        .w_full()
        .gap(3.0)
        .pl(18.0)
        .pr(18.0)
        .pt(12.0)
        .transition(appear());
    for (index, item) in queue.iter().enumerate() {
        let queued_text = &item.text;
        let edit_index = index;
        let remove_index = index;
        if state.queue_edit_index == Some(index) {
            let editor = text_input(&state.queue_edit_text, TextStyle::new(12.0, 450.0).lh(18.0))
                .key("queue-edit")
                .label(crate::i18n::localize("Edit queued message".into()))
                .grow(1.0)
                .min_w(0.0)
                .h(24.0)
                .px(6.0)
                .py(2.0)
                .radius(5.0)
                .fill(color(INK))
                .border_sides([1.0; 4], color(MUTED))
                .color(color(TEXT))
                .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
                .on_edit(|s: &mut State| &mut s.queue_edit_text)
                .on_submit(|s: &mut State, _| s.commit_queue_edit())
                .on_input_key(|s: &mut State, event: &rune::KeyEvent, _| {
                    if s.queue_edit_text.is_composing() {
                        return false;
                    }
                    if event.key == rune::Key::Escape {
                        s.cancel_queue_edit();
                        true
                    } else {
                        false
                    }
                });
            list = list.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .border_sides([0.0, 0.0, 0.0, 2.0], color(FAINT))
                    .pl(9.0)
                    .py(2.0)
                    .child(editor)
                    .child(queue_icon_button(
                        &format!("queue-remove-{index}"),
                        &icons::CLOSE,
                        &remove_title,
                        move |s: &mut State| s.remove_queued(remove_index),
                    )),
            );
        } else {
            list = list.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .border_sides([0.0, 0.0, 0.0, 2.0], color(FAINT))
                    .pl(9.0)
                    .py(2.0)
                    .child(
                        text(queued_text.clone())
                            .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
                            .color(color(MUTED))
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    )
                    .child(queue_icon_button(
                        &format!("queue-edit-{index}"),
                        &icons::PENCIL_EDIT,
                        &edit_title,
                        move |s: &mut State| s.begin_edit_queued(edit_index),
                    ))
                    .child(queue_icon_button(
                        &format!("queue-remove-{index}"),
                        &icons::CLOSE,
                        &remove_title,
                        move |s: &mut State| s.remove_queued(remove_index),
                    )),
            );
        }
    }
    Some(list)
}

/// The button that asks a failed turn again.
fn retry_button(state: &State) -> El {
    let title = crate::i18n::localize("Retry".to_owned());
    let enabled = state.can_switch();
    let mut control = row()
        .key("turn-retry")
        .role("button")
        .label(title.as_str())
        .focusable(enabled)
        .disabled(!enabled)
        .h(24.0)
        .px(8.0)
        .gap(5.0)
        .radius(6.0)
        .hover_fill(color(WASH))
        .child(glyph(&icons::RELOAD, 12.0, ERROR))
        .child(label(title.as_str(), 11.5, 600.0, ERROR));
    if enabled {
        control = control.on_press(State::retry_turn);
    }
    control
}

fn popover_panel(key: &str, width: f32) -> El {
    let ink = color(INK);
    let edge = color(LINE).alpha(0.55);
    col()
        .key(key)
        .w(width)
        .self_start()
        .padding(4.0)
        .gap(1.0)
        .radius(POPOVER_R)
        .backdrop_blur(rune::BackdropBlur::new(20.0).saturate(1.4))
        .fill(Color::TRANSPARENT)
        .gradient(ink.alpha(0.86), ink.alpha(0.76))
        .border_sides([1.0; 4], edge)
        .box_shadow(rune::Shadow {
            x: 0.0,
            y: 1.0,
            blur: 0.0,
            spread: 0.0,
            color: Color::WHITE.alpha(0.09),
            inset: true,
        })
        .box_shadow(rune::Shadow {
            x: 0.0,
            y: 1.0,
            blur: 2.0,
            spread: 0.0,
            color: Color::BLACK.alpha(0.06),
            inset: false,
        })
        .box_shadow(rune::Shadow {
            x: 0.0,
            y: 10.0,
            blur: 24.0,
            spread: -12.0,
            color: Color::BLACK.alpha(0.20),
            inset: false,
        })
        .box_shadow(rune::Shadow {
            x: 0.0,
            y: 24.0,
            blur: 56.0,
            spread: -22.0,
            color: Color::BLACK.alpha(0.30),
            inset: false,
        })
        .transition(appear())
}

fn popover_row(
    key: &str,
    icon: &'static Icon,
    title: &str,
    trailing: Option<String>,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let mut control = row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(true)
        .w_full()
        .center_y()
        .gap(9.0)
        .px(9.0)
        .py(7.0)
        .radius(8.0)
        .hover_fill(color(TEXT).alpha(0.07))
        .child(rune::icon(icon, 15.0).color(color(MUTED)))
        .child(
            label(title, 13.0, 500.0, TEXT)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    if let Some(trailing) = trailing {
        control = control.child(
            text(trailing)
                .font(TextStyle::new(11.0, 450.0).lh(16.0))
                .color(color(FAINT)),
        );
    }
    control.on_press(action)
}

fn popover_back_row(title: &str, action: impl Fn(&mut State) + 'static) -> El {
    row()
        .key("knowledge-menu-back")
        .role("button")
        .label(title)
        .focusable(true)
        .w_full()
        .center_y()
        .gap(8.0)
        .px(9.0)
        .py(7.0)
        .radius(8.0)
        .hover_fill(color(TEXT).alpha(0.07))
        .child(label("\u{2039}", 13.0, 450.0, MUTED))
        .child(
            label(title, 13.0, 500.0, MUTED)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        )
        .on_press(action)
}

fn menu_note(text_value: String) -> El {
    label(text_value, 11.5, 450.0, MUTED)
        .px(9.0)
        .py(7.0)
        .wrap_anywhere()
}

fn knowledge_menu(state: &State) -> El {
    let width = if state.knowledge_panel == KnowledgeMenuPanel::Folder
        && state.project_menu_open
        && state.project_browser_open
        && state.picker_owner == Some(ProjectPickerOwner::Workdir)
    {
        320.0
    } else {
        240.0
    };
    let mut panel = popover_panel("knowledge-menu", width).radius(11.0);
    match state.knowledge_panel {
        KnowledgeMenuPanel::Root => {
            if let Some(draft) = state.draft.as_ref() {
                let dir = draft.workdir.as_deref().unwrap_or("").trim();
                let (label_text, title_text) = if dir.is_empty() {
                    (
                        shared_word("gui.wd.none", "Default folder"),
                        shared_word("gui.wd.none_h", "Work in the default folder"),
                    )
                } else {
                    (workdir_base(dir).to_owned(), dir.to_owned())
                };
                panel = panel.child(
                    popover_row(
                        "at-folder-row",
                        &icons::FOLDER,
                        &shared_word("gui.at.folder", "Folder"),
                        Some(label_text),
                        State::open_knowledge_folder,
                    )
                    .help(title_text),
                );
            }
            let picked = state.knowledge_pick.len();
            let trailing = (picked > 0).then(|| picked.to_string());
            panel.child(popover_row(
                "knowledge-bases-row",
                &icons::KNOWLEDGE,
                &shared_word("gui.at.bases", "Knowledge bases"),
                trailing,
                State::open_knowledge_bases,
            ))
        }
        KnowledgeMenuPanel::Bases => {
            let bases_title = shared_word("gui.at.bases", "Knowledge bases");
            panel = panel.child(popover_back_row(&bases_title, State::back_knowledge_menu));
            let Some(bases) = state.knowledge_bases.as_ref() else {
                return panel.child(menu_note(shared_word(
                    "gui.at.loading",
                    "Reading the bases...",
                )));
            };
            if bases.is_empty() {
                return panel.child(menu_note(shared_word(
                    "gui.at.no_bases",
                    "No knowledge bases yet",
                )));
            }
            for base in bases {
                let id = base.id.clone();
                let picked = state.knowledge_pick.contains(&id);
                let documents = base.documents.to_string();
                let count = crate::i18n::shared_fill("gui.at.documents", &[("n", &documents)]);
                panel = panel.child(
                    row()
                        .key(format!("knowledge-base-{id}"))
                        .role("menuitemcheckbox")
                        .checked(picked)
                        .label(base.name.as_str())
                        .focusable(true)
                        .w_full()
                        .center_y()
                        .gap(8.0)
                        .px(9.0)
                        .py(7.0)
                        .radius(8.0)
                        .hover_fill(color(TEXT).alpha(0.07))
                        .child(if picked {
                            rune::icon(&icons::TICK, 11.0).color(color(AMBER))
                        } else {
                            el().size(11.0, 11.0)
                        })
                        .child(
                            label(base.name.as_str(), 13.0, 500.0, TEXT)
                                .grow(1.0)
                                .min_w(0.0)
                                .truncate(),
                        )
                        .child(
                            text(count)
                                .font(TextStyle::new(11.0, 450.0).lh(16.0))
                                .color(color(FAINT)),
                        )
                        .on_press(move |s: &mut State| s.toggle_knowledge_base(&id)),
                );
            }
            panel
        }
        KnowledgeMenuPanel::Folder => {
            let folder_title = shared_word("gui.at.folder", "Folder");
            panel = panel.child(popover_back_row(&folder_title, State::back_knowledge_menu));
            if state.project_menu_open
                && state.project_browser_open
                && state.picker_owner == Some(ProjectPickerOwner::Workdir)
            {
                if let Some(listing) = state.project_browser.as_ref() {
                    if state.project_show_drives {
                        panel =
                            panel.child(drives_list(state, listing, ProjectPickerOwner::Workdir));
                    } else {
                        panel = panel.child(folder_browser(
                            state,
                            listing,
                            ProjectPickerOwner::Workdir,
                        ));
                    }
                } else {
                    panel = panel.child(menu_note(shared_word(
                        "gui.wd.loading",
                        "Reading the folder...",
                    )));
                }
                if let Some(error) = &state.project_browser_error {
                    panel = panel.child(menu_note(error.clone()));
                }
                return panel;
            }
            let default_title = shared_word("gui.wd.none", "Default folder");
            panel = panel.child(popover_row(
                "at-folder-default",
                &icons::FOLDER,
                &default_title,
                None,
                |s: &mut State| s.set_draft_workdir(None),
            ));
            for dir in state.recent_workdirs() {
                let name = workdir_base(&dir).to_owned();
                let path = dir.clone();
                let taken = dir.clone();
                panel = panel.child(
                    popover_row(
                        &format!("at-folder-{name}"),
                        &icons::FOLDER,
                        &name,
                        None,
                        move |s: &mut State| s.set_draft_workdir(Some(taken.clone())),
                    )
                    .help(path),
                );
            }
            let (open_title, action): (String, fn(&mut State)) = if state.folder_dialog {
                (
                    shared_word("gui.wd.open", "Choose a local folder..."),
                    State::pick_workdir,
                )
            } else {
                (
                    shared_word("gui.wd.open_remote", "Browse the host's folders..."),
                    State::open_workdir_browser,
                )
            };
            panel = panel.child(popover_row(
                "at-folder-open",
                &icons::FOLDER,
                &open_title,
                None,
                action,
            ));
            if let Some(error) = &state.project_browser_error {
                panel = panel.child(menu_note(error.clone()));
            }
            panel
        }
    }
}

/// The tier a conversation runs in, and the menu of tiers the chip opens: the
/// three, from the strictest to the one with no brakes, each with the
/// sentence that explains it and a tick on the one in force.
fn permission_menu(state: &State) -> El {
    let mut panel = col()
        .key("permission-menu")
        .w_full()
        .padding(10.0)
        .gap(6.0)
        .radius(POPOVER_R)
        .fill(color(PAPER))
        .box_shadow(popover_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear())
        .child(label(crate::i18n::tr("Permission"), 12.5, 600.0, MUTED));
    for tier in PERMISSION_TIERS.iter() {
        let id = tier.id.to_owned();
        let picked = state.permission == tier.id;
        let name = crate::i18n::tr(tier.name);
        let sub = crate::i18n::tr(tier.sub);
        let ink = if tier.risk { ERROR } else { TEXT };
        panel = panel.child(
            row()
                .key(format!("permission-tier-{id}"))
                .role("menuitemradio")
                .checked(picked)
                .label(name.as_str())
                .described_by(format!("permission-sub-{id}"))
                .focusable(true)
                .w_full()
                .gap(9.0)
                .px(6.0)
                .py(4.0)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(glyph(perm_icon(tier.id), 13.0, ink))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child(label(name.as_str(), 12.5, 600.0, TEXT))
                        .child(
                            label(sub.as_str(), 11.0, 450.0, MUTED)
                                .key(format!("permission-sub-{id}"))
                                .wrap_anywhere(),
                        ),
                )
                .child(if picked {
                    glyph(&icons::TICK, 13.0, GOLD)
                } else {
                    el().size(13.0, 13.0)
                })
                .on_press(move |s: &mut State| s.choose_permission(&id)),
        );
    }
    panel.child(label(
        crate::i18n::tr("Takes effect from the next tool call."),
        11.0,
        450.0,
        MUTED,
    ))
}

/// The chip that says which tier a conversation runs in: its glyph alone in
/// the bar, with the mode's name in the hover pill and the accessible name.
fn permission_chip(state: &State) -> El {
    let tier = state.permission_tier();
    let name = crate::i18n::tr(tier.name);
    let aria = crate::i18n::fill("Permission: {mode}", &[("mode", &name)]);
    let open = state.permission_menu_open;
    let ink = if tier.risk {
        color(CLAY)
    } else {
        color(RAIL_INK)
    };
    let mut control = row()
        .key("permission-chip")
        .role("button")
        .label(aria.as_str())
        .help(name)
        .has_popup(HasPopup::Menu)
        .expanded(open)
        .focusable(true)
        .h(32.0)
        .pl(11.0)
        .pr(9.0)
        .gap(6.0)
        .center_y()
        .center()
        .hover_fill(color(TEXT).alpha(0.05))
        .child(rune::icon(perm_icon(tier.id), 14.0).color(ink));
    if open {
        control = control.fill(color(TEXT).alpha(0.05));
    }
    control.on_press(State::toggle_permission_menu)
}

fn current_model_id(state: &State) -> String {
    if let Some((model, _)) = state.draft.as_ref().and_then(|draft| draft.model.as_ref()) {
        return model.clone();
    }
    state
        .models
        .as_ref()
        .map(|options| options.model.clone())
        .unwrap_or_default()
}

fn current_provider_slug(state: &State) -> String {
    if let Some((_, provider)) = state.draft.as_ref().and_then(|draft| draft.model.as_ref()) {
        return provider.clone();
    }
    state
        .models
        .as_ref()
        .map(|options| options.provider.clone())
        .unwrap_or_default()
}

fn current_provider_mark(state: &State) -> El {
    let model = current_model_id(state);
    let slug = current_provider_slug(state);
    if let Some(options) = &state.models {
        let short = model.rsplit('/').next().unwrap_or(&model);
        let found = options
            .providers
            .iter()
            .find(|provider| !slug.is_empty() && provider.slug == slug)
            .or_else(|| {
                options.providers.iter().find(|provider| {
                    provider
                        .models
                        .iter()
                        .any(|candidate| candidate == &model || candidate == short)
                })
            });
        if let Some(provider) = found {
            return provider_mark(state, &provider.name, &provider.slug, 16.0);
        }
    }
    el().size(16.0, 16.0)
}

/// The chip that names the model, in the session segment beside the
/// permission glyph and the context ring.
fn model_chip(state: &State, compact: bool) -> El {
    let title = model_chip_label(state);
    let current = current_model_id(state);
    let open = state.model_picker_open;
    let loading = state.model_busy && current.is_empty();
    let tip = if state.catalogue_failed() {
        shared_word("gui.model.retry_load", "Click to retry loading the model")
    } else if current.is_empty() {
        title.clone()
    } else {
        current
    };
    let mut control = row()
        .key("model-chip")
        .role("button")
        .label(title.as_str())
        .help(tip)
        .has_popup(HasPopup::Listbox)
        .expanded(open)
        .focusable(!loading)
        .disabled(loading)
        .h(32.0)
        .pl(10.0)
        .pr(8.0)
        .gap(6.0)
        .center_y()
        .hover_fill(color(COMPOSER_HOVER))
        .press_fill(color(COMPOSER_HOVER))
        .shrink()
        .min_w(0.0)
        .child(current_provider_mark(state))
        .child(
            text(title)
                .font(TextStyle::new(13.0, 450.0).lh(18.0))
                .color(color(COMPOSER_INK))
                .truncate(),
        )
        .child(rune::icon(&icons::CHEVRON_DOWN, 12.0).color(color(RAIL_QUIET)));
    if compact {
        control = control.max_w(150.0);
    }
    if open {
        control = control.fill(color(COMPOSER_HOVER));
    }
    control.on_press(State::toggle_model_picker)
}

/// The colour the ring and its number take: quiet while the window has
/// room, gold while it is filling, clay when it is nearly out.
fn context_ink(pct: u32) -> Tone {
    if pct >= 90 {
        ERROR
    } else if pct >= 70 {
        GOLD
    } else {
        MUTED
    }
}

/// Three decimals is a thousandth of a unit on a 20-unit ring: finer than the
/// ring can show, and coarse enough to read.
fn round3(v: f64) -> f64 {
    (v * 1000.0).round() / 1000.0
}

/// The point the fill stops at: the top of the circle, turned clockwise for
/// the share the window is filled.
fn ring_end(pct: u32) -> (f64, f64) {
    let angle = (-90.0 + 360.0 * (pct as f64 / 100.0)).to_radians();
    let x = RING_CENTER + RING_RADIUS * angle.cos();
    let y = RING_CENTER + RING_RADIUS * angle.sin();
    (round3(x), round3(y))
}

/// The ring's markup: the track, and the fill over it from the top, for
/// the share the window is filled.
///
/// The fill is an arc of its own rather than a dashed circle: a rune icon is
/// one colour, so the track is that colour dimmed, and a dash would have to
/// place its gap against the circle's own start point, which is the
/// renderer's business and not ours.
fn context_ring_body(pct: u32) -> String {
    let mut body = format!(
        concat!(
            "<svg viewBox=\"0 0 20 20\" fill=\"none\">",
            "<circle cx=\"{cx}\" cy=\"{cx}\" r=\"{r}\" stroke=\"currentColor\" ",
            "stroke-width=\"{w}\" opacity=\"0.25\"/>",
        ),
        cx = RING_CENTER,
        r = RING_RADIUS,
        w = RING_STROKE,
    );
    if pct >= 100 {
        body.push_str(&format!(
            concat!(
                "<circle cx=\"{cx}\" cy=\"{cx}\" r=\"{r}\" stroke=\"currentColor\" ",
                "stroke-width=\"{w}\"/>",
            ),
            cx = RING_CENTER,
            r = RING_RADIUS,
            w = RING_STROKE,
        ));
    } else if pct > 0 {
        let (x, y) = ring_end(pct);
        body.push_str(&format!(
            concat!(
                "<path d=\"M {cx} {sy} A {r} {r} 0 {large} 1 {x} {y}\" ",
                "stroke=\"currentColor\" stroke-width=\"{w}\"/>",
            ),
            cx = RING_CENTER,
            sy = round3(RING_CENTER - RING_RADIUS),
            r = RING_RADIUS,
            large = u8::from(pct > 50),
            x = x,
            y = y,
            w = RING_STROKE,
        ));
    }
    body.push_str("</svg>");
    body
}

/// The ring, drawn once a window is known: one drawn from a guessed
/// denominator would look measured, and it is not.
fn context_ring(state: &State, ink: Color) -> Option<El> {
    if state.context_max == 0 {
        return None;
    }
    let pct = state.context_pct();
    let body = context_ring_body(pct);
    let icon = rune::Icon::from_restricted_svg(format!("context-{pct}"), &body).ok()?;
    Some(rune::icon(icon, 14.0).color(ink))
}

/// A count of tokens, said the way the web client says one: 175.6k, 4.2k, 940.
fn fmt_tokens(n: u64) -> String {
    if n < 1000 {
        return n.to_string();
    }
    let thousands = n as f64 / 1000.0;
    if n >= 10000 {
        format!("{}k", thousands.round() as i64)
    } else {
        format!("{:.1}k", thousands)
    }
}

/// The window's fill, said twice: the ring draws it and the number beside
/// the ring says it, because a ring alone reads as a loading spinner. The
/// sentence the hover pill and the accessible name share is one string, so a
/// mouse and a screen reader are told the same thing.
fn context_chip(state: &State, show_number: bool) -> Option<El> {
    let pct = state.context_pct();
    let ink = if pct >= 90 {
        color(CLAY)
    } else if pct >= 70 {
        color(theme::GOLD)
    } else {
        color(MUTED)
    };
    let ring = context_ring(state, ink)?;
    let used = fmt_tokens(state.context_used);
    let max = fmt_tokens(state.context_max);
    let tip = crate::i18n::shared_fill(
        "gui.ctx.tip",
        &[("used", &used), ("max", &max), ("pct", &pct.to_string())],
    );
    let mut control = row()
        .key("context-chip")
        .role("button")
        .label(tip.as_str())
        .help(tip)
        .has_popup(HasPopup::Dialog)
        .expanded(state.context_menu_open)
        .focusable(true)
        .h(32.0)
        .pl(9.0)
        .pr(12.0)
        .gap(6.0)
        .center_y()
        .center()
        .hover_fill(color(TEXT).alpha(0.05))
        .child(ring);
    if show_number {
        control = control.child(
            text(format!("{pct}%"))
                .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                .color(ink),
        );
    }
    if state.context_menu_open {
        control = control.fill(color(TEXT).alpha(0.05));
    }
    Some(control.on_press(State::toggle_context_menu))
}

#[cfg(test)]
mod ctx_tests {
    use super::{ctx_cells, fmt_tokens_card};
    use crate::protocol::CtxParts;

    #[test]
    fn a_count_of_tokens_is_said_the_way_the_card_says_one() {
        assert_eq!(fmt_tokens_card(940), "940");
        assert_eq!(fmt_tokens_card(4_200), "4.2K");
        assert_eq!(fmt_tokens_card(156_000), "156K");
    }

    #[test]
    fn the_cells_are_the_filled_ones() {
        let parts = CtxParts {
            system: 40_000,
            conversation: 60_000,
            ..CtxParts::default()
        };
        let cells = ctx_cells(Some(&parts), 100_000, 200_000);
        assert_eq!(cells.len(), 56);
        assert_eq!(cells.iter().filter(|cell| **cell == "system").count(), 22);
        assert_eq!(
            cells.iter().filter(|cell| **cell == "conversation").count(),
            34
        );
    }

    #[test]
    fn a_window_nobody_divided_is_one_block() {
        let cells = ctx_cells(None, 100_000, 200_000);
        assert_eq!(cells.len(), 56);
        assert!(cells.iter().all(|cell| cell.is_empty()));
    }

    #[test]
    fn a_part_too_small_for_a_cell_keeps_one() {
        let parts = CtxParts {
            system: 100_000,
            skills: 1,
            ..CtxParts::default()
        };
        let cells = ctx_cells(Some(&parts), 100_001, 200_000);
        assert_eq!(cells.iter().filter(|cell| **cell == "skills").count(), 1);
    }
}

#[cfg(test)]
mod jump_up_tests {
    use super::up_pill_offered;
    use crate::app::State;

    #[test]
    fn the_way_up_is_offered_while_the_reader_reads_back() {
        let mut state = State::default();
        assert!(!state.away_from_tail);
        assert!(!up_pill_offered(&state));
        state.away_from_tail = true;
        assert!(up_pill_offered(&state));
    }
}

#[cfg(test)]
mod failure_bar_tests {
    use super::failure_words;
    use crate::app::State;

    #[test]
    fn the_failure_bar_says_what_the_gateway_said() {
        let mut state = State::default();
        assert!(failure_words(&state).is_none());
        state.failure_bar = Some("The gateway disconnected.".into());
        assert_eq!(
            failure_words(&state).as_deref(),
            Some("The gateway disconnected.")
        );
    }
}

#[cfg(test)]
mod clarify_tests {
    use super::clarify_recommended;
    use crate::protocol::ClarifyQuestion;

    fn request(recommended: &str) -> ClarifyQuestion {
        ClarifyQuestion {
            recommended: recommended.into(),
            ..Default::default()
        }
    }

    #[test]
    fn the_choice_the_tool_would_pick_is_marked() {
        let asked = request("The release notes");
        assert!(clarify_recommended(&asked, "The release notes"));
        assert!(!clarify_recommended(&asked, "The setup guide"));
    }

    #[test]
    fn a_question_that_names_nothing_marks_nothing() {
        let asked = request("");
        assert!(!clarify_recommended(&asked, "The release notes"));
    }
}

#[cfg(test)]
mod search_tests {
    use super::{search_count_text, search_empty_text, search_marks};
    use crate::app::State;
    use crate::protocol::{SearchHit, Session};
    use rune::TextEdit;

    fn searching(term: &str) -> State {
        let mut state = State::default();
        state.demo();
        state.search = TextEdit::new(term);
        state
    }

    #[test]
    fn the_count_says_how_many_conversations_and_messages_were_found() {
        let mut state = searching("release");
        state.search_sessions();
        let matches = state.search_matches();
        assert_eq!(matches.len(), 3);
        assert_eq!(
            search_count_text(&state, &matches),
            "3 conversations, 1 messages"
        );
    }

    #[test]
    fn a_search_that_is_still_running_says_so() {
        let mut state = searching("release");
        state.searching = true;
        assert_eq!(search_count_text(&state, &[]), "Searching messages...");
    }

    #[test]
    fn a_search_that_found_nothing_says_so() {
        let mut state = searching("zzz");
        state.search_sessions();
        assert_eq!(search_empty_text(&state), "No conversation matches that.");
        let pending = searching("zzz");
        assert_eq!(search_empty_text(&pending), "No conversation matches that.");
    }

    #[test]
    fn search_marks_find_every_case_insensitive_hit() {
        assert_eq!(search_marks("Plan the plan", "PLAN"), vec![(0, 4), (9, 13)]);
        assert!(search_marks("Plan", "").is_empty());
        assert!(search_marks("Plan", "zzz").is_empty());
    }

    #[test]
    fn a_row_found_only_by_a_message_carries_no_excerpt() {
        let mut state = State::default();
        state.sessions = vec![Session::new("s1".into(), "Alpha")];
        state.searched_term = "zzz".into();
        state.search = TextEdit::new("zzz");
        state.hits = vec![SearchHit {
            session_id: "s1".into(),
            text: "the zzz word".into(),
            message_index: Some(0),
            role: Some("user".into()),
        }];
        let matches = state.search_matches();
        assert_eq!(matches.len(), 1);
        assert!(!matches[0].local);
        assert_eq!(matches[0].hits.len(), 1);
    }
}

#[cfg(test)]
mod rail_badge_tests {
    use super::rail_badge;
    use crate::app::State;

    #[test]
    fn a_row_that_waits_for_nothing_carries_no_count() {
        assert!(rail_badge(0).is_none());
        assert!(rail_badge(1).is_some());
    }

    #[test]
    fn the_preview_waits_for_the_reader_on_one_group() {
        let mut state = State::default();
        state.demo();
        assert_eq!(state.desk_needing_you(), 1);
    }
}

#[cfg(test)]
mod gate_tests {
    use super::{gate_before_after, gate_config_rows, gate_targets};
    use serde_json::json;

    #[test]
    fn a_batch_of_changes_is_a_row_of_its_own_each() {
        let evidence = json!({
            "action": "set",
            "changes": [
                {"action": "set", "setting": "session.model", "was": "pi", "value": "qwen"},
                {"action": "set", "setting": "channels.slack.enabled", "was": "false", "value": "true"}
            ]
        });
        let rows = gate_config_rows(&evidence);
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0]["setting"], "session.model");
    }

    #[test]
    fn a_change_of_its_own_is_a_row_of_its_own() {
        let evidence =
            json!({"action": "set", "setting": "session.model", "was": "pi", "value": "qwen"});
        assert_eq!(gate_config_rows(&evidence).len(), 1);
    }

    #[test]
    fn a_change_says_the_value_it_has_and_the_value_it_would_have() {
        let row =
            json!({"action": "set", "setting": "session.model", "was": "pi", "value": "qwen"});
        let (was, now) = gate_before_after(&row, "set");
        assert_eq!(was, "pi");
        assert_eq!(now, "qwen");
    }

    #[test]
    fn a_setting_that_was_never_set_says_it_was_the_default() {
        let row = json!({
            "action": "set",
            "setting": "session.model",
            "was": "pi",
            "was_default": true,
            "value": "qwen"
        });
        let (was, now) = gate_before_after(&row, "set");
        assert!(was.starts_with("pi"), "the old value is lost: {was}");
        assert!(was.ends_with("(default)"), "the default is not said: {was}");
        assert_eq!(now, "qwen");
    }

    #[test]
    fn the_blocked_connections_are_named_by_their_binary_and_host() {
        let evidence =
            json!({"targets": [{"binary": "curl", "host": "api.example.com", "port": 443}]});
        assert_eq!(
            gate_targets(&evidence),
            vec!["curl -> api.example.com:443".to_owned()]
        );
    }
}

#[cfg(test)]
mod fresh_tests {
    use super::is_fresh;
    use crate::app::State;
    use crate::protocol::Session;

    #[test]
    fn welcome_shows_for_empty_conversations_but_not_imported_ones() {
        let mut state = State::default();
        assert!(is_fresh(&state));
        state.selected = Some(Session::new("tui:one".into(), "One"));
        assert!(is_fresh(&state));
        if let Some(session) = state.selected.as_mut() {
            session.source = "imported".into();
        }
        assert!(!is_fresh(&state));
        state.selected = Some(Session::new("tui:two".into(), "Two"));
        state.opening = true;
        assert!(!is_fresh(&state));
    }
}

#[cfg(test)]
mod turn_nav_tests {
    use super::{reading_turn, turn_nav_ago, turn_nav_said};
    use crate::app::{Entry, Role, RuntimeTurn};
    use crate::clock::Moment;

    fn entry(role: Role, text: &str) -> Entry {
        Entry {
            id: 1,
            role,
            text: text.to_owned(),
            tool: None,
            delivery: None,
            artifact: None,
            runtime: None,
            notice: None,
            fold: None,
            when: None,
            think_live: false,
            think_started: 0.0,
            think_ms: None,
            mid_turn: false,
        }
    }

    #[test]
    fn the_reading_turn_is_the_last_question_above_the_line() {
        assert_eq!(reading_turn(&[true, true, false, false], false), Some(1));
        assert_eq!(reading_turn(&[false, false], false), Some(0));
        assert_eq!(reading_turn(&[], false), None);
    }

    #[test]
    fn at_the_bottom_the_last_turn_is_the_one_being_read() {
        assert_eq!(reading_turn(&[true, true, false], true), Some(2));
    }

    #[test]
    fn a_question_reads_as_one_line_without_its_attachment_markers() {
        let question = entry(
            Role::User,
            "Review  the release\nchecks.\n[Attachment: notes.md (path: /tmp/notes.md)]",
        );
        assert_eq!(turn_nav_said(&question), "Review the release checks.");
    }

    #[test]
    fn a_question_of_only_files_names_them() {
        let question = entry(
            Role::User,
            "[Attachment: notes.md (path: /tmp/notes.md)]\n[Attachment: list.md (path: /tmp/list.md)]",
        );
        assert_eq!(turn_nav_said(&question), "notes.md, list.md");
    }

    #[test]
    fn a_turn_nobody_typed_says_what_set_it_off() {
        crate::i18n::set_language("en");
        let mut question = entry(Role::User, "");
        question.runtime = Some(RuntimeTurn {
            id: 1,
            origin: "cron".into(),
            note: "every 5m".into(),
        });
        assert_eq!(turn_nav_said(&question), "Scheduled");
    }

    #[test]
    fn how_long_ago_climbs_minutes_hours_days() {
        crate::i18n::set_language("en");
        let now = Moment {
            year: 2026,
            month: 12,
            day: 21,
            hour: 12,
            minute: 0,
        };
        assert_eq!(turn_nav_ago(&now, &now), "just now");
        assert_eq!(
            turn_nav_ago(
                &Moment {
                    hour: 11,
                    minute: 30,
                    ..now
                },
                &now
            ),
            "30m ago"
        );
        assert_eq!(
            turn_nav_ago(
                &Moment {
                    hour: 10,
                    minute: 0,
                    ..now
                },
                &now
            ),
            "2h ago"
        );
        assert_eq!(
            turn_nav_ago(
                &Moment {
                    day: 19,
                    hour: 12,
                    minute: 0,
                    ..now
                },
                &now
            ),
            "2d ago"
        );
    }
}

#[cfg(test)]
mod skills_tests;

#[cfg(test)]
mod ring_tests {
    use super::{context_ink, context_ring_body, ring_end};

    #[test]
    fn the_fill_runs_from_the_top_of_the_ring() {
        let body = context_ring_body(78);
        assert!(body.contains(r#"d="M 10 2.4 A"#), "{body}");
        assert!(body.contains("A 7.6 7.6 0 1 1"), "{body}");
    }

    #[test]
    fn a_window_nobody_filled_has_no_arc() {
        let body = context_ring_body(0);
        assert!(!body.contains("<path"), "{body}");
    }

    #[test]
    fn a_full_window_is_a_whole_ring() {
        let body = context_ring_body(100);
        assert!(!body.contains("<path"), "{body}");
        assert_eq!(body.matches("<circle").count(), 2, "{body}");
    }

    #[test]
    fn the_arc_stops_where_the_window_is_full() {
        assert_eq!(ring_end(0), (10.0, 2.4));
        assert_eq!(ring_end(25), (17.6, 10.0));
        assert_eq!(ring_end(50), (10.0, 17.6));
        assert_eq!(ring_end(75), (2.4, 10.0));
    }

    #[test]
    fn the_ring_says_when_the_window_needs_thinking_about() {
        assert_eq!(context_ink(69), super::MUTED);
        assert_eq!(context_ink(70), super::GOLD);
        assert_eq!(context_ink(89), super::GOLD);
        assert_eq!(context_ink(90), super::ERROR);
    }
}

/// The parts of the window, in the order the card lists them: what is
/// fixed first, then the tools the request offered and the traffic the turn
/// spent on them, then what the model thought, then the conversation with the
/// files riding in it, and last what this turn recalled on top of it.
const CTX_PARTS: [&str; 8] = [
    "system",
    "tools",
    "tool_calls",
    "reasoning",
    "conversation",
    "files",
    "memory",
    "skills",
];

/// The colour a part wears. The two tool parts share the tools colour.
fn ctx_part_ink(part: &str) -> Tone {
    match part {
        "system" => CTX_SYSTEM,
        "tools" | "tool_calls" => CTX_TOOLS,
        "reasoning" => CTX_REASONING,
        "conversation" => CTX_CONVERSATION,
        "files" => CTX_FILES,
        "memory" => CTX_MEMORY,
        "skills" => CTX_SKILLS,
        _ => RULE,
    }
}

/// What a part is worth, in tokens.
fn ctx_part_tokens(parts: &CtxParts, part: &str) -> u64 {
    match part {
        "system" => parts.system,
        "tools" => parts.tools,
        "tool_calls" => parts.tool_calls,
        "reasoning" => parts.reasoning,
        "conversation" => parts.conversation,
        "files" => parts.files,
        "memory" => parts.memory,
        _ => parts.skills,
    }
}

/// The window as cells: the filled ones only, each wearing the colour of the
/// part it belongs to. A part too small for a cell of its own keeps one all
/// the same, so a part the fill cannot show is still visible; the cell that
/// costs comes off the part with the most slack.
fn ctx_cells(parts: Option<&CtxParts>, used: u64, max: u64) -> Vec<&'static str> {
    const CELLS: usize = 112;
    if max == 0 || used == 0 {
        return Vec::new();
    }
    let filled = (((CELLS as f64) * (used as f64) / (max as f64)).round() as usize).clamp(1, CELLS);
    let Some(parts) = parts else {
        return vec![""; filled];
    };
    let total: u64 = CTX_PARTS
        .iter()
        .map(|part| ctx_part_tokens(parts, part))
        .sum();
    if total == 0 {
        return vec![""; filled];
    }
    let mut shares: Vec<(f64, usize, u64)> = CTX_PARTS
        .iter()
        .map(|part| {
            let tokens = ctx_part_tokens(parts, part);
            let quota = (tokens as f64 / total as f64) * filled as f64;
            (quota, quota.floor() as usize, tokens)
        })
        .collect();
    for share in shares.iter_mut() {
        if share.2 > 0 && share.1 == 0 {
            share.1 = 1;
        }
    }
    let mut sum: usize = shares.iter().map(|share| share.1).sum();
    while sum > filled {
        let donor = shares
            .iter_mut()
            .filter(|share| share.1 > 1)
            .max_by(|a, b| {
                (b.0 - b.1 as f64)
                    .partial_cmp(&(a.0 - a.1 as f64))
                    .unwrap_or(std::cmp::Ordering::Equal)
            });
        let Some(donor) = donor else { break };
        donor.1 -= 1;
        sum -= 1;
    }
    let mut order: Vec<usize> = (0..shares.len()).collect();
    order.sort_by(|a, b| {
        let rest = |share: &(f64, usize, u64)| share.0 - share.1 as f64;
        rest(&shares[*b])
            .partial_cmp(&rest(&shares[*a]))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    for index in order {
        if sum >= filled {
            break;
        }
        shares[index].1 += 1;
        sum += 1;
    }
    let mut cells = Vec::with_capacity(filled);
    for (index, share) in shares.iter().enumerate() {
        for _ in 0..share.1 {
            cells.push(CTX_PARTS[index]);
        }
    }
    cells.truncate(filled);
    cells
}

/// A count of tokens, said the way the card says one: 156K, 4.2K, 940.
fn fmt_tokens_card(n: u64) -> String {
    if n < 1000 {
        return n.to_string();
    }
    let k = (n as f64 / 100.0).round() / 10.0;
    format!("{k}K")
}

/// The row a part takes in the card: its dot, its name, and what it is worth.
/// A row nested under another is indented by its own dot, so the counts keep
/// one column however deep the row sits. The key names the row; the part
/// names the colour it wears, which the group's children share.
fn ctx_row(key: &str, part: &str, name: &str, tokens: u64, nested: bool) -> El {
    let dot = if nested { 6.0 } else { 7.0 };
    row()
        .key(format!("ctx-row-{key}"))
        .gap(9.0)
        .center_y()
        .py(4.0)
        .child(
            el().size(dot, dot)
                .radius(2.0)
                .ml(if nested { 16.0 } else { 0.0 })
                .fill(color(ctx_part_ink(part))),
        )
        .child(col().grow(1.0).min_w(0.0).child(label(
            name,
            if nested { 12.5 } else { 13.0 },
            500.0,
            TEXT,
        )))
        .child(label(fmt_tokens_card(tokens).as_str(), 11.5, 450.0, MUTED))
}

/// The card the ring opens: the window, and what is filling it. The headline
/// is the same number the ring draws, so the two can never disagree; the grid
/// below it is the fill as cells, coloured by the part each cell belongs to,
/// and the rows under the grid are those parts with their own counts, the two
/// tool parts nested under one Tools total.
fn context_card(state: &State) -> Option<El> {
    if state.context_max == 0 {
        return None;
    }
    let pct = state.context_pct();
    let used = fmt_tokens_card(state.context_used);
    let max = fmt_tokens_card(state.context_max);
    let left = fmt_tokens_card(state.context_max.saturating_sub(state.context_used));
    let of = shared_fill("gui.ctx.of", "of {max} tokens", &[("max", &max)]);
    let ink = context_ink(pct);
    let mut card = col()
        .key("context-card")
        .w_full()
        .px(16.0)
        .py(13.0)
        .radius(POPOVER_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE));
    card = card.child(
        row()
            .w_full()
            .gap(8.0)
            .center_y()
            .justify_between()
            .child(label(
                shared_word("gui.ctx.title", "Context window").as_str(),
                14.0,
                600.0,
                TEXT,
            ))
            .child(
                row()
                    .key("context-model")
                    .px(8.0)
                    .py(3.0)
                    .radius(CTL_R)
                    .max_w(150.0)
                    .fill(color(PANEL))
                    .child(label(model_chip_label(state).as_str(), 10.5, 500.0, MUTED).truncate()),
            ),
    );
    card = card.child(
        row()
            .w_full()
            .gap(8.0)
            .items_baseline()
            .justify_between()
            .mt(12.0)
            .child(
                row()
                    .gap(6.0)
                    .items_baseline()
                    .child(label(used.as_str(), 32.0, 400.0, TEXT))
                    .child(label(of.as_str(), 12.5, 450.0, MUTED)),
            )
            .child(
                row()
                    .key("context-pct")
                    .px(8.0)
                    .py(3.0)
                    .radius(CTL_R)
                    .fill(color(ink).alpha(0.12))
                    .child(label(format!("{pct}%").as_str(), 11.5, 600.0, ink)),
            ),
    );
    let cells = ctx_cells(
        state.context_parts.as_ref(),
        state.context_used,
        state.context_max,
    );
    let mut grid = col().key("context-cells").gap(2.0).mt(13.0).mb(14.0);
    for line in cells.chunks(28) {
        let mut cells_line = row().gap(2.0);
        for part in line {
            cells_line = cells_line.child(
                el().size(7.2, 7.2)
                    .radius(2.0)
                    .fill(color(ctx_part_ink(part))),
            );
        }
        grid = grid.child(cells_line);
    }
    card = card.child(grid);
    if let Some(parts) = state.context_parts.as_ref() {
        card = card.child(ctx_row(
            "system",
            "system",
            shared_word("gui.ctx.part.system", "System prompt").as_str(),
            parts.system,
            false,
        ));
        card = card.child(ctx_row(
            "tools",
            "tools",
            shared_word("gui.ctx.part.tools", "Tools").as_str(),
            parts.tools + parts.tool_calls,
            false,
        ));
        card = card.child(ctx_row(
            "tool-prompt",
            "tools",
            shared_word("gui.ctx.part.tool_prompt", "Tool prompt").as_str(),
            parts.tools,
            true,
        ));
        card = card.child(ctx_row(
            "tool-calls",
            "tool_calls",
            shared_word("gui.ctx.part.tool_calls", "Tool calls").as_str(),
            parts.tool_calls,
            true,
        ));
        card = card.child(ctx_row(
            "reasoning",
            "reasoning",
            shared_word("gui.ctx.part.reasoning", "Reasoning").as_str(),
            parts.reasoning,
            false,
        ));
        card = card.child(ctx_row(
            "conversation",
            "conversation",
            shared_word("gui.ctx.part.conversation", "Messages").as_str(),
            parts.conversation,
            false,
        ));
        card = card.child(ctx_row(
            "files",
            "files",
            shared_word("gui.ctx.part.files", "Files").as_str(),
            parts.files,
            false,
        ));
        card = card.child(ctx_row(
            "memory",
            "memory",
            shared_word("gui.ctx.part.memory", "Memory").as_str(),
            parts.memory,
            false,
        ));
        card = card.child(ctx_row(
            "skills",
            "skills",
            shared_word("gui.ctx.part.skills", "Skills").as_str(),
            parts.skills,
            false,
        ));
        card = card.child(
            label(
                shared_word(
                    "gui.ctx.estimate",
                    "Local estimate of this turn's prompt, without the reply.",
                )
                .as_str(),
                11.5,
                450.0,
                MUTED,
            )
            .mt(8.0)
            .wrap_anywhere(),
        );
    } else {
        card = card.child(
            label(
                shared_word(
                    "gui.ctx.noparts",
                    "The breakdown appears after the next turn.",
                )
                .as_str(),
                12.0,
                450.0,
                MUTED,
            )
            .mb(4.0),
        );
    }
    card = card.child(
        row()
            .key("context-foot")
            .w_full()
            .mt(10.0)
            .pt(9.0)
            .border_sides([1.0, 0.0, 0.0, 0.0], color(RULE).alpha(0.6))
            .child(label(
                shared_fill("gui.ctx.left", "{n} left", &[("n", &left)]).as_str(),
                12.5,
                600.0,
                ink,
            )),
    );
    Some(card)
}

/// The card the ring opens, hung over the transcript and anchored to the
/// chip that opened it, so the composer stays where it was. A press outside
/// it, or Escape, closes it; the chip is the way back in.
fn context_card_layer(state: &State, light: bool) -> Vec<El> {
    let mut layer = Vec::new();
    if !state.context_menu_open {
        return layer;
    }
    let Some(card) = context_card(state) else {
        return layer;
    };
    let mut kit = raven_kit(light);
    kit.popover_escape = true;
    rune_kit::Popover::new("context-card")
        .anchor_key("context-chip")
        .open(true)
        .placement(rune_kit::Placement::TopEnd)
        .gutter(8.0)
        .width(288.0)
        .padding(0.0)
        .surface_fill(color(BASE))
        .label(shared_word("gui.ctx.title", "Context window"))
        .on_close(|s: &mut State| s.close_context_menu())
        .child(card)
        .build_overlay(&kit, &mut layer);
    layer
}

/// The mark that names a tier: the shape on the chip is the shape the open
/// list shows for the tier it names.
fn perm_icon(id: &str) -> &'static rune::Icon {
    match id {
        "ask" => &icons::PERM_ASK,
        "full" => &icons::PERM_FULL,
        _ => &icons::PERM_SMART,
    }
}
/// The bar over the composer: the task group the next message moves on,
/// named in the conversation it belongs to.
fn move_on_bar(held: &MoveOn) -> El {
    let title = held.title.clone();
    let group = held.group.clone();
    let summary = held.summary.clone();
    let label_text = shared_word("gui.tasks.board.move_on", "Move on");
    let bar_label = shared_word(
        "gui.tasks.board.move_on_bar",
        "The task your next message moves on",
    );
    let clear_label = shared_word("gui.tasks.board.move_on_clear", "Don't move this task on");
    let mut body = col().grow(1.0).min_w(0.0).gap(0.0).child(
        row()
            .w_full()
            .min_w(0.0)
            .items_baseline()
            .gap(6.0)
            .child(plain(label_text, 12.5, 450.0, FAINT).shrink())
            .child(plain(title, 12.5, 500.0, TEXT).shrink().truncate())
            .child(plain_mono(group, 11.0, 450.0, FAINT).shrink()),
    );
    if !summary.is_empty() {
        body = body.child(plain(summary, 12.5, 450.0, MUTED).truncate());
    }
    col().w_full().px(10.0).pt(8.0).pb(2.0).child(
        row()
            .key("move-on-bar")
            .role("note")
            .label(bar_label)
            .w_full()
            .items_start()
            .gap(8.0)
            .py(6.0)
            .pl(10.0)
            .pr(4.0)
            .corners([0.0, 8.0, 8.0, 0.0])
            .border_sides([0.0, 0.0, 0.0, 2.0], color(FAINT))
            .fill(color(RAISED))
            .child(body)
            .child(
                row()
                    .key("move-on-clear")
                    .role("button")
                    .label(clear_label.clone())
                    .help(clear_label)
                    .focusable(true)
                    .size(22.0, 22.0)
                    .center()
                    .radius(11.0)
                    .hover_fill(color(LINE_SOFT))
                    .hover_group()
                    .child(glyph(&icons::CLOSE, 13.0, FAINT).group_color(color(TEXT)))
                    .on_press(State::clear_move_on),
            ),
    )
}

/// The seam on the composer's top edge: the reader drags it to make the
/// field taller, the way the web client's composer is resized.
fn composer_grip(state: &State) -> El {
    let start = state.composer_height;
    row()
        .key("composer-grip")
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .h(12.0)
        .justify_center()
        .center_y()
        .hit()
        .hover_group()
        .cursor(rune::Cursor::ResizeRow)
        .help(shared_word(
            "gui.composer.resize",
            "Drag to resize the composer",
        ))
        .child(
            el().w(32.0)
                .h(3.0)
                .radius(1.5)
                .fill(color(COMPOSER_LINE))
                .group_fill(color(COMPOSER_PH)),
        )
        .on_drag(move |s: &mut State, d: &mut rune::Drag, _| {
            if d.phase == rune::Phase::Down {
                d.set_data_rect([start, 0.0, 0.0, 0.0]);
            } else {
                let start = d.data_rect()[0];
                s.resize_composer(start, d.dy);
            }
        })
}

fn plus_menu() -> El {
    let mut panel = popover_panel("plus-menu", 220.0).radius(11.0);
    panel = panel.child(popover_row(
        "plus-upload",
        &icons::PAPERCLIP,
        &shared_word("gui.plus.upload", "Upload files"),
        None,
        State::plus_pick_upload,
    ));
    panel.child(popover_row(
        "plus-template",
        &icons::DECK_TEMPLATE,
        &shared_word("gui.plus.template", "Pick a deck template"),
        None,
        State::plus_pick_template,
    ))
}

fn dock_toggle_button(
    key: &str,
    title: &str,
    open: bool,
    body: El,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let mut control = row()
        .key(key)
        .role("button")
        .label(title)
        .help(title)
        .has_popup(HasPopup::Dialog)
        .expanded(open)
        .focusable(true)
        .size(32.0, 32.0)
        .center()
        .radius(16.0)
        .hover_fill(color(COMPOSER_HOVER))
        .child(body);
    if open {
        control = control.fill(color(COMPOSER_HOVER));
    }
    control.on_press(action)
}

fn plus_toggle_button(state: &State) -> El {
    let open = state.plus_menu_open;
    let title = shared_word("gui.plus.add", "Add");
    let body = rune::icon(if open { &icons::CLOSE } else { &icons::PLUS }, 18.0).color(if open {
        color(COMPOSER_INK)
    } else {
        color(MUTED)
    });
    dock_toggle_button("plus-toggle", &title, open, body, State::toggle_plus_menu)
}

fn at_toggle_button(state: &State) -> El {
    let open = state.knowledge_menu_open;
    let title = shared_word("gui.at.point", "What this is about");
    let picked = state.knowledge_pick.len();
    let mut control = row()
        .key("knowledge-toggle")
        .role("button")
        .label(title.as_str())
        .help(title)
        .has_popup(HasPopup::Dialog)
        .expanded(open)
        .focusable(true)
        .size(32.0, 32.0)
        .center()
        .radius(16.0)
        .hover_fill(color(COMPOSER_HOVER))
        .child(
            text("@")
                .font(TextStyle::new(17.0, 450.0).lh(22.0))
                .color(if picked > 0 {
                    color(AMBER)
                } else if open {
                    color(COMPOSER_INK)
                } else {
                    color(MUTED)
                }),
        );
    if picked > 0 {
        control = control.child(
            el().key("knowledge-count")
                .a11y_hidden()
                .pin(None, Some(-1.0), Some(-2.0), None)
                .min_w(13.0)
                .h(13.0)
                .px(3.0)
                .radius(7.0)
                .fill(color(AMBER))
                .center()
                .child(
                    text(picked.to_string())
                        .font(TextStyle::new(9.5, 600.0).mono().lh(13.0))
                        .color(color(INK)),
                ),
        );
    }
    if open {
        control = control.fill(color(COMPOSER_HOVER));
    }
    control.on_press(State::toggle_knowledge_menu)
}

fn attachment_tray(state: &State, hover_none: bool) -> Option<El> {
    if state.attachments.is_empty() {
        return None;
    }
    let mut tray = row()
        .key("attachments")
        .w_full()
        .flex_wrap()
        .items_start()
        .gap(10.0)
        .px(18.0)
        .pt(16.0);
    for (index, attachment) in state.attachments.iter().enumerate() {
        let remove_index = index;
        let remove_title =
            crate::i18n::shared_fill("gui.att.remove", &[("name", attachment.name.as_str())]);
        if let Some(pixels) = state.pictures.get(&attachment.path) {
            let shown = attachment.name.clone();
            let opened = pixels.clone();
            let picture = el()
                .key(format!("attach-picture-{index}"))
                .role("button")
                .label(shown.as_str())
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .absolute(0.0, 0.0)
                .size(64.0, 64.0)
                .radius(8.0)
                .pixels_fit(pixels, SurfaceFit::Fill)
                .on_press(move |s: &mut State| {
                    s.open_lightbox(opened.clone(), shown.clone());
                });
            let remove_overlay = row()
                .key(format!("attach-remove-{index}"))
                .role("button")
                .label(remove_title.clone())
                .help(remove_title)
                .focusable(true)
                .hover_group()
                .pin(None, Some(3.0), Some(3.0), None)
                .size(20.0, 20.0)
                .center()
                .radius(6.0)
                .fill(color(INK).alpha(0.72))
                .group_opacity(if hover_none { 1.0 } else { 0.0 }, 1.0)
                .child(
                    rune::icon(&icons::CLOSE, 11.0)
                        .color(color(TEXT))
                        .group_color(color(CHAT_INK)),
                )
                .on_press(move |s: &mut State| s.remove_attachment(remove_index));
            let tile = el()
                .key(format!("attach-tile-{index}"))
                .size(64.0, 64.0)
                .hover_group_pointer()
                .hover_motion_within(hover_fade(), hover_fade())
                .child(picture)
                .child(remove_overlay);
            tray = tray.child(tile);
        } else {
            let tip = if attachment.uploading {
                format!(
                    "{} \u{b7} {}",
                    attachment.name,
                    crate::i18n::shared("gui.att.uploading")
                        .unwrap_or_else(|| "Uploading...".into())
                )
            } else if let Some(size) = attachment.size {
                dotted(&attachment.name, &file_size(size))
            } else {
                attachment.name.clone()
            };
            let badge = el()
                .size(14.0, 14.0)
                .center()
                .child(
                    rune::icon(&icons::FILE_01, 14.0)
                        .key(format!("attach-file-icon-{index}"))
                        .color(color(MUTED))
                        .group_opacity(if hover_none { 0.0 } else { 1.0 }, 0.0),
                )
                .child(
                    row()
                        .key(format!("attach-remove-{index}"))
                        .role("button")
                        .label(remove_title.clone())
                        .help(remove_title)
                        .focusable(true)
                        .hover_group()
                        .absolute(0.0, 0.0)
                        .size(14.0, 14.0)
                        .center()
                        .radius(4.0)
                        .hover_fill(color(RAISED))
                        .group_opacity(if hover_none { 1.0 } else { 0.0 }, 1.0)
                        .child(
                            rune::icon(&icons::CLOSE, 10.0)
                                .color(color(FAINT))
                                .group_color(color(CHAT_INK)),
                        )
                        .on_press(move |s: &mut State| s.remove_attachment(remove_index)),
                );
            let mut chip = row()
                .key(format!("attach-file-{index}"))
                .center_y()
                .gap(4.0)
                .pl(4.0)
                .pr(6.0)
                .h(22.0)
                .radius(6.0)
                .fill(color(ATT_BG))
                .help(tip)
                .hover_group()
                .hover_motion_within(hover_fade(), hover_fade())
                .child(badge)
                .child(
                    label(attachment.name.as_str(), 13.0, 450.0, TEXT)
                        .max_w(100.0)
                        .truncate(),
                );
            if attachment.uploading {
                chip = chip.child(
                    text(
                        crate::i18n::shared("gui.att.uploading")
                            .unwrap_or_else(|| "Uploading...".into()),
                    )
                    .font(TextStyle::new(10.5, 450.0).mono().lh(14.0))
                    .color(color(FAINT)),
                );
            }
            tray = tray.child(chip);
        }
    }
    Some(tray)
}

fn send_button(state: &State) -> El {
    let send_word = shared_word("gui.send", "Send");
    let stop_word = shared_word("gui.stop", "Stop");
    if state.sending || state.stopping {
        return row()
            .key("send")
            .role("button")
            .label(stop_word.clone())
            .help(stop_word)
            .focusable(false)
            .disabled(true)
            .size(32.0, 32.0)
            .center()
            .radius(16.0)
            .fill(color(SEND_ON))
            .child(spinner(18.0, SEND_ON_INK));
    }
    let running = state.running;
    let stoppable = running && state.can_switch() && state.turn.is_some();
    if stoppable {
        return row()
            .key("send")
            .role("button")
            .label(stop_word.clone())
            .help(stop_word)
            .focusable(true)
            .size(32.0, 32.0)
            .center()
            .radius(16.0)
            .fill(color(SEND_ON))
            .child(el().size(10.0, 10.0).radius(2.0).fill(color(SEND_ON_INK)))
            .on_press(State::stop);
    }
    let enabled = if running {
        state.can_inject() || state.can_queue()
    } else {
        state.can_send()
    };
    let (fill, ink) = if is_fresh(state) {
        let fill = if enabled {
            color(WARM)
        } else {
            color(WARM).mix(color(PAPER), 0.25)
        };
        (fill, color(INK_ON_BADGE))
    } else if enabled {
        (color(SEND_ON), color(SEND_ON_INK))
    } else {
        (color(SEND_OFF), color(SEND_OFF_INK))
    };
    let control = row()
        .key("send")
        .role("button")
        .label(send_word.clone())
        .help(send_word)
        .focusable(enabled)
        .disabled(!enabled)
        .size(32.0, 32.0)
        .center()
        .radius(16.0)
        .fill(fill);
    let control = control.child(rune::icon(&icons::SEND_UP, 16.0).color(ink));
    if enabled {
        control.on_press(State::send)
    } else {
        control
    }
}

fn dock_segment(state: &State, dock_width: f32, compact: bool) -> El {
    let mut seg = row()
        .key("chrome-seg")
        .h(32.0)
        .center_y()
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(COMPOSER_HOVER))
        .border_sides([0.5; 4], color(COMPOSER_LINE))
        .mr(8.0)
        .shrink()
        .min_w(0.0);
    if dock_width >= 280.0 {
        seg = seg
            .child(permission_chip(state))
            .child(el().w(1.0).h(14.0).fill(color(COMPOSER_LINE)));
    }
    seg = seg.child(model_chip(state, compact));
    if dock_width >= 320.0 {
        if let Some(chip) = context_chip(state, dock_width >= 480.0) {
            seg = seg
                .child(el().w(1.0).h(14.0).fill(color(COMPOSER_LINE)))
                .child(chip);
        }
    }
    seg
}

fn composer(state: &State, limit: f32, layout: Layout, hover_none: bool) -> El {
    let narrow = layout.narrow();
    let compact = compact_dock(layout, state);
    let fresh = is_fresh(state);
    let width = layout.chat_width(state);
    let gutter = if fresh { width * 0.04 } else { GUTTER };
    let column = if fresh { WELCOME_COLUMN } else { COLUMN };
    let dock_width = (width - gutter * 2.0).clamp(0.0, column);
    let typing = layout.keyboard > 0.5;
    let mut footer = col()
        .key("composer-area")
        .w_full()
        .max_w(column + gutter * 2.0)
        .px(gutter)
        .pt(if typing {
            6.0
        } else if fresh || state.running || state.waiting_for_subagents() {
            0.0
        } else {
            10.0
        })
        .pb(if typing { 6.0 } else { 22.0 })
        .gap(if narrow { 6.0 } else { 9.0 });
    if (state.running || state.waiting_for_subagents()) && !typing {
        footer = footer.child(live_meter(state, narrow));
    }
    if let Some(held) = state.move_on_for() {
        footer = footer.child(move_on_bar(held));
    }
    if let Some(notice) = &state.branch_notice {
        footer = footer.child(
            row()
                .key("branch-notice")
                .w_full()
                .gap(8.0)
                .center_y()
                .child(glyph(&icons::BRANCH, 12.0, GOLD))
                .child(label("Branched", 12.0, 600.0, GOLD))
                .child(
                    label(notice.as_str(), 12.5, 500.0, MUTED)
                        .grow(1.0)
                        .wrap_anywhere(),
                ),
        );
    }
    if let Some(message) = &state.error {
        footer = footer.child(
            row()
                .key("turn-error")
                .w_full()
                .gap(10.0)
                .center_y()
                .child(label(message, 13.0, 500.0, ERROR).grow(1.0).wrap_anywhere())
                .child(retry_button(state)),
        );
    }
    let mut asks = col().w_full().gap(9.0);
    let mut has_asks = false;
    if let Some(request) = &state.confirm {
        asks = asks.child(confirm_card(state, request));
        has_asks = true;
    }
    if let Some(form) = state.clarify() {
        asks = asks.child(clarify_card(state, form));
        has_asks = true;
    }
    if let Some(request) = &state.credential {
        asks = asks.child(credential_card(state, request));
        has_asks = true;
    }
    if let Some(message) = &state.ask_error {
        asks = asks.child(label(message, 12.5, 500.0, ERROR).wrap_anywhere());
        has_asks = true;
    }
    let approval_request = state.approval_for();
    let stacked = has_asks && approval_request.is_some();
    if let Some(pending) = approval_request {
        asks = asks.child(approval(state, pending));
        has_asks = true;
    }
    if has_asks {
        footer = footer.child(
            col()
                .key("composer-asks")
                .w_full()
                .max_h(if stacked {
                    (layout.visible_height() * 0.28).min(360.0)
                } else {
                    360.0
                })
                .scroll(ScrollSpec::default())
                .transition(appear())
                .child(asks)
                .scroll_bar_styled(overlay_bar()),
        );
    }
    if let Some(rule) = &state.saved_rule {
        footer = footer.child(granted_rule(state, rule));
    } else if let Some(notice) = &state.rule_notice {
        footer = footer.child(
            row()
                .key("approval-grant")
                .w_full()
                .gap(10.0)
                .center_y()
                .child(
                    label(notice.as_str(), 12.5, 500.0, MUTED)
                        .grow(1.0)
                        .wrap_anywhere(),
                ),
        );
    }
    if state.selected.is_none() && state.draft.is_none() {
        return footer;
    }
    if state.composer_confirm_clear {
        footer = footer.child(
            col()
                .key("composer-clear-confirm")
                .w_full()
                .padding(12.0)
                .gap(8.0)
                .radius(9.0)
                .fill(color(WASH))
                .border_sides([1.0; 4], color(AMBER_DP))
                .transition(appear())
                .child(label(
                    shared_word("gui.clear_title", "Clear session"),
                    13.0,
                    650.0,
                    GOLD,
                ))
                .child(
                    label(
                        shared_word(
                            "gui.clear_body",
                            "This deletes every message in this session; the session itself stays.",
                        ),
                        12.5,
                        500.0,
                        TEXT,
                    )
                    .wrap_anywhere(),
                )
                .child(
                    row()
                        .w_full()
                        .justify_end()
                        .gap(8.0)
                        .child(button(
                            "clear-cancel",
                            shared_word("gui.cancel", "Cancel").as_str(),
                            false,
                            true,
                            State::cancel_clear,
                        ))
                        .child(button(
                            "clear-confirm",
                            shared_word("gui.clear_yes", "Clear").as_str(),
                            true,
                            !state.slash_busy,
                            State::confirm_clear,
                        )),
                ),
        );
    }
    if let Some(status) = &state.composer_status {
        footer = footer.child(
            label(status.as_str(), 12.5, 500.0, MUTED)
                .key("composer-status")
                .wrap_anywhere(),
        );
    }
    let placeholder = if state.selected.is_some() {
        shared_word(
            "gui.composer.ph_session",
            "Continue the conversation\u{2026}",
        )
    } else {
        shared_word("gui.composer_ph", "What can I help you with today?")
    };
    let editor_size = if fresh { 16.0 } else { FS_BODY };
    let mut editor = text_input(&state.composer, TextStyle::new(editor_size, 400.0).lh(26.0))
        .key("composer")
        .label(crate::i18n::localize("Message to Raven".into()))
        .w_full()
        .min_h(
            state
                .composer_height
                .min(limit)
                .max(if fresh { 58.0 } else { 52.0 }),
        )
        .color(color(COMPOSER_INK))
        .placeholder(placeholder, color(COMPOSER_PH))
        .reveal_caret_on_focus(true);
    if state.connection == Connection::Online {
        editor = editor
            .on_edit(|s: &mut State| &mut s.composer)
            .on_input_change(|s: &mut State, _| s.composer_changed())
            .on_submit(|s: &mut State, _| s.send())
            .on_input_paste(
                |s: &mut State, content: &rune::ClipboardContent, _tx: &mut rune::Tx| {
                    s.paste_attachments(content)
                },
            )
            .on_input_key(
                |s: &mut State, event: &rune::KeyEvent, _tx: &mut rune::Tx| s.composer_key(event),
            );
    } else {
        editor = editor.disabled(true);
    }
    let mut panel = col()
        .key("composer-panel")
        .w_full()
        .radius(if fresh { 22.0 } else { COMPOSER_R })
        .backdrop_blur(50.0)
        .fill(if state.drop_active {
            color(SET_ACCENT_WASH)
        } else if fresh {
            color(PAPER).mix(color(PAGE), 0.18)
        } else {
            color(COMPOSER_BG)
        })
        .border_sides(
            if state.drop_active || fresh {
                [1.0; 4]
            } else {
                [0.5; 4]
            },
            color(if state.drop_active {
                AMBER
            } else if fresh && state.composer_focused {
                WARM
            } else if fresh {
                LINE
            } else {
                COMPOSER_LINE
            }),
        )
        .on_focus_within_change(|s: &mut State, within, _| s.composer_focused = within);
    panel = if fresh && state.composer_focused {
        panel.box_shadow(shadow(0.0, 0.0, 3.0, color(FOCUS_WARM).alpha(0.18)))
    } else if fresh {
        panel
            .box_shadow(shadow(12.0, 32.0, 0.0, color(RING)))
            .box_shadow(shadow(2.0, 6.0, 0.0, color(RING)))
    } else {
        panel.shadow(
            0.0,
            if state.composer_focused { 24.0 } else { 20.0 },
            color(COMPOSER_SH),
        )
    };
    if state.drop_active {
        panel = panel.box_shadow(rune::Shadow {
            x: 0.0,
            y: 0.0,
            blur: 0.0,
            spread: 1.0,
            color: color(GOLD),
            inset: false,
        });
    }
    panel = panel.child(composer_grip(state));
    if state.drop_active {
        panel = panel.child(
            label("Drop files to attach", 12.0, 600.0, GOLD)
                .key("composer-drop-hint")
                .px(18.0)
                .pt(10.0),
        );
    }
    let slash_rows = composer_slash_rows(&state.composer.text);
    if !slash_rows.is_empty() {
        let slash_label = shared_word("gui.commands", "Commands");
        let slash_title = shared_word("gui.session_commands", "Session commands");
        let mut list = col()
            .key("composer-slash-list")
            .role("listbox")
            .label(slash_label)
            .w_full()
            .gap(4.0)
            .px(10.0)
            .pt(8.0)
            .transition(appear())
            .child(
                label(slash_title.as_str(), 11.5, 600.0, MUTED)
                    .key("composer-slash-title")
                    .px(6.0),
            );
        for (command, help) in slash_rows {
            list = list.child(
                button(
                    &format!("slash-{}", &command[1..]),
                    &dashed(&command, &crate::i18n::tr(help)),
                    false,
                    true,
                    move |s: &mut State| s.run_slash(command),
                )
                .w_full(),
            );
        }
        panel = panel.child(list);
    }
    if state.permission_menu_open {
        panel = panel.child(
            col()
                .key("composer-permission-menu")
                .w_full()
                .px(10.0)
                .pt(8.0)
                .child(permission_menu(state)),
        );
    }
    if state.templates_open {
        panel = panel.child(
            col()
                .key("composer-templates")
                .w_full()
                .px(10.0)
                .pt(8.0)
                .child(templates_panel(state)),
        );
    }
    if let Some(status) = &state.attach_status {
        panel = panel.child(
            label(status.as_str(), 12.0, 500.0, ERROR)
                .key("composer-attach-status")
                .px(18.0)
                .pt(8.0)
                .wrap_anywhere(),
        );
    }
    if let Some(tray) = attachment_tray(state, hover_none) {
        panel = panel.child(tray);
    }
    if let Some(rows) = queued_rows(state) {
        panel = panel.child(rows);
    }
    panel = panel
        .child(
            col()
                .key("composer-editor-area")
                .w_full()
                .px(if fresh {
                    if narrow { 16.0 } else { 22.0 }
                } else {
                    18.0
                })
                .pt(if typing {
                    8.0
                } else if fresh {
                    if narrow { 14.0 } else { 20.0 }
                } else {
                    16.0
                })
                .child(
                    col()
                        .key("draft-scroll")
                        .w_full()
                        .max_h(limit)
                        .scroll(ScrollSpec::default())
                        .child(editor),
                ),
        )
        .child({
            row()
                .key("composer-dock")
                .w_full()
                .center_y()
                .gap(2.0)
                .pt(if fresh {
                    if narrow { 9.0 } else { 12.0 }
                } else {
                    10.0
                })
                .pr(if fresh && !narrow { 16.0 } else { 12.0 })
                .pb(if fresh && !narrow {
                    15.0
                } else if fresh {
                    9.0
                } else {
                    12.0
                })
                .pl(if fresh {
                    if narrow { 12.0 } else { 16.0 }
                } else {
                    10.0
                })
                .child(plus_toggle_button(state))
                .child(at_toggle_button(state))
                .child(el().grow(1.0))
                .child(dock_segment(state, dock_width, compact))
                .child(send_button(state))
        });
    let mut dock = footer.child(panel);
    if fresh && layout.visible_height() > if narrow { 745.0 } else { 620.0 } {
        dock = dock.child(quick_tasks(dock_width));
    }
    if state.plus_menu_open {
        dock = dock.child(pop_overlay(plus_menu().anchored(
            "plus-toggle",
            rune::Side::Top,
            rune::Align::Start,
            6.0,
        )));
    }
    if state.knowledge_menu_open {
        dock = dock.child(pop_overlay(knowledge_menu(state).anchored(
            "knowledge-toggle",
            rune::Side::Top,
            rune::Align::Start,
            6.0,
        )));
    }
    dock
}

fn desk_file_kind(name: &str) -> &'static str {
    let ext = file_extension(name);
    match ext.as_str() {
        "md" | "markdown" => "md",
        "png" | "jpg" | "jpeg" | "gif" | "webp" | "bmp" | "ico" | "avif" => "img",
        "svg" => "svg",
        "pdf" => "pdf",
        "doc" | "docx" | "ppt" | "pptx" | "key" | "xls" | "xlsx" => "office",
        "csv" | "tsv" => "csv",
        "json" => "json",
        _ => "other",
    }
}

fn desk_file_tone(kind: &str) -> Tone {
    match kind {
        "md" => SKY,
        "img" | "svg" | "pdf" | "office" => CLAY,
        "csv" | "json" => GREEN,
        _ => MUTED,
    }
}

fn desk_deliverable_row(file: &Deliverable) -> El {
    let title = file
        .title
        .clone()
        .filter(|title| !title.trim().is_empty())
        .unwrap_or_else(|| file.name.clone());
    let path = file.path.clone();
    let kind = desk_file_kind(&file.name);
    let extension = file_extension(&file.name);
    let letters = if extension.is_empty() {
        shared_word("gui.arts.file", "File")
    } else {
        extension.chars().take(4).collect::<String>().to_uppercase()
    };
    let mark = col()
        .size(27.0, 27.0)
        .center()
        .radius(7.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(LINE))
        .child(
            text(letters)
                .font(TextStyle::new(8.5, 500.0).mono().lh(11.0))
                .color(color(desk_file_tone(kind))),
        );
    let mut meta = vec![file.name.clone()];
    let size = file_size(file.size);
    if !size.is_empty() && file.size > 0 {
        meta.push(size);
    }
    let meta = meta.join(" \u{b7} ");
    let caption = col()
        .grow(1.0)
        .min_w(0.0)
        .gap(2.0)
        .child(
            label(
                title.clone(),
                11.5,
                500.0,
                if file.missing { MUTED } else { TEXT },
            )
            .truncate(),
        )
        .child(
            text(meta)
                .font(TextStyle::new(9.5, 450.0).mono().lh(14.0))
                .color(color(FAINT))
                .shrink()
                .truncate(),
        );
    let mut entry = row()
        .key(format!("desk-deliverable-{}", file.path))
        .role("button")
        .label(title.clone())
        .help(
            file.description
                .clone()
                .unwrap_or_else(|| file.path.clone()),
        )
        .focusable(true)
        .press_on_return()
        .grow(1.0)
        .min_w(0.0)
        .h(44.0)
        .hit()
        .center_y()
        .gap(9.0)
        .px(10.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .hover_fill(color(PANEL))
        .child(mark)
        .child(caption);
    if file.missing {
        entry = entry.child(
            row()
                .px(5.0)
                .radius(7.0)
                .border_sides([1.0; 4], color(LINE))
                .child(
                    text(shared_word("gui.arts.missing", "[missing]"))
                        .font(TextStyle::new(9.0, 450.0).mono().lh(14.0))
                        .color(color(CLAY)),
                ),
        );
    } else {
        entry = entry.on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.desk_open_deliverable(&path);
        });
    }
    let mut row_el = row()
        .key(format!("desk-deliverable-row-{}", file.path))
        .w_full()
        .center_y()
        .child(entry);
    if !file.missing && !file.download_path.is_empty() {
        let download_path = file.download_path.clone();
        let download_name = file.name.clone();
        let download_title = shared_word("gui.arts.download", "Download");
        row_el = row_el.child(
            row()
                .key(format!("desk-deliverable-download-{}", file.path))
                .role("button")
                .label(download_title.as_str())
                .help(download_title)
                .focusable(true)
                .size(24.0, 24.0)
                .center()
                .radius(6.0)
                .hover_fill(color(PANEL))
                .child(glyph(&icons::DOWNLOAD, 14.0, MUTED))
                .on_press(move |s: &mut State| {
                    s.request_download(&download_path, &download_name);
                }),
        );
    }
    row_el
}

fn desk_change_row(key: &str, path: &str, kind: &str, added: u64, deleted: u64) -> El {
    let (letter, tone) = match kind {
        "delete" => ("D", CLAY),
        "add" => ("A", GREEN),
        _ => ("M", GOLD),
    };
    let mut counts = row().gap(5.0).shrink();
    if added > 0 {
        counts = counts.child(mono_label(format!("+{}", added), 10.5, 450.0, GREEN));
    }
    if deleted > 0 {
        counts = counts.child(mono_label(format!("-{}", deleted), 10.5, 450.0, CLAY));
    }
    row()
        .key(format!("desk-change-{key}"))
        .role("button")
        .label(path.to_owned())
        .focusable(true)
        .press_on_return()
        .w_full()
        .h(38.0)
        .hit()
        .center_y()
        .gap(8.0)
        .px(11.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .hover_fill(color(PANEL))
        .child(
            col()
                .size(22.0, 22.0)
                .center()
                .radius(6.0)
                .fill(color(tone).alpha(0.15))
                .child(mono_label(letter, 10.0, 450.0, tone)),
        )
        .child(
            text(path.to_owned())
                .font(TextStyle::new(11.0, 450.0).mono().lh(16.0))
                .color(color(TEXT))
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        )
        .child(counts)
}

fn desk_empty(icon: &'static Icon, title: &str) -> El {
    col()
        .key("desk-empty")
        .w_full()
        .grow(1.0)
        .min_h(140.0)
        .center()
        .gap(5.0)
        .padding(12.0)
        .child(glyph(icon, 30.0, LINE))
        .child(label(title, 12.0, 600.0, TEXT))
}

fn desk_bottom_limit(state: &State, layout: Layout, composer_h: f32) -> f32 {
    let drawn = state.selected.is_some() || state.draft.is_some();
    let anchor_top = crate::app::desk_anchor_top(layout.topbar());
    let floor = anchor_top + crate::app::DESK_MIN_SIZE;
    if drawn {
        let top = layout.visible_height() - layout.bottom_inset() - composer_h;
        (top + 10.0 - 12.0).max(floor)
    } else {
        (layout.visible_height() - crate::app::DESK_VIEWPORT_GUTTER).max(floor)
    }
}

fn desk_palette(state: &State, layout: Layout, composer_h: f32) -> El {
    let viewport = [layout.width - layout.safe_right, layout.height];
    let mut window = viewport;
    if layout.width > SPLIT_COMPACT {
        window[0] -= desk::width(state, layout);
    }
    let limit = desk_bottom_limit(state, layout, composer_h);
    let topbar = layout.safe_top + (TOPBAR_HEIGHT + 34.0) * 0.5;
    let bounds = if state.desk_palette_detached {
        viewport
    } else {
        window
    };
    let geom = crate::app::desk_display_geometry(state.desk_geometry(), bounds, limit, topbar);
    let body_fill = state.desk_tab == "tasks";
    let mut panel = col()
        .key("desk-palette")
        .role("dialog")
        .label(shared_word("gui.workspace", "Workspace"))
        .absolute(geom.x, geom.y)
        .w(geom.w)
        .h(geom.h)
        .radius(14.0)
        .fill(color(DESK_GLASS))
        .backdrop_blur(rune::BackdropBlur::new(26.0).saturate(1.3))
        .border_sides([1.0; 4], color(DESK_EDGE))
        .box_shadow(rune::Shadow {
            inset: true,
            ..shadow(
                1.0,
                0.0,
                0.0,
                color(Tone::rgba(0xffffff, 0.7, 0xffebc8, 0.05)),
            )
        })
        .box_shadow(if light_mode() {
            shadow(30.0, 70.0, -34.0, Color::srgb_u8(60, 45, 20).alpha(0.45))
        } else {
            shadow(40.0, 90.0, -36.0, Color::BLACK.alpha(0.9))
        })
        .box_shadow(if light_mode() {
            shadow(2.0, 6.0, 0.0, Color::srgb_u8(60, 45, 20).alpha(0.06))
        } else {
            shadow(0.0, 90.0, -30.0, Color::srgb_u8(233, 180, 76).alpha(0.12))
        })
        .clip_rounded(14.0);
    let enter = Easing::cubic(0.16, 1.0, 0.3, 1.0);
    if motion_allowed() {
        let at = rune::Vec2::new(1.0, 0.0);
        panel = panel
            .transition(Transition::asymmetric(
                Transition::scale_anchor(0.965, at).combined(Transition::offset(0.0, -6.0)),
                Transition::scale_anchor(0.985, at).combined(Transition::offset(0.0, -4.0)),
            ))
            .transition_motion(
                Curve::tween(0.19, enter),
                Curve::tween(0.13, Easing::cubic(0.33, 0.0, 0.68, 0.0)),
            )
            .frame_motion(desk::settle());
    } else {
        panel = panel
            .transition(Transition::none())
            .frame_motion(Anim::INSTANT);
    }
    let tabs_def: [(&'static str, &'static str, &str, &'static Icon); 3] = [
        (
            "deliverables",
            "gui.ws.deliverables",
            "Deliverables",
            &icons::PACKAGE,
        ),
        ("tasks", "gui.ws.tasks", "Tasks", &icons::BOT),
        ("changes", "gui.ws.changes", "Diff", &icons::DIFF),
    ];
    let mut tabs = row().w_full().items_center().gap(4.0);
    let tight = geom.w < 330.0;
    for (id, key, fallback, icon) in tabs_def {
        let selected = state.desk_tab == id;
        let word = shared_word(key, fallback);
        let busy = id == "tasks" && state.board_is_updating();
        let unseen = if selected {
            0
        } else {
            state.desk_tab_unseen(id)
        };
        let compact_tab = !selected && geom.w <= 250.0;
        let ink = if selected { BASE } else { MUTED };
        let mut tab = row()
            .key(format!("desk-tab-{id}"))
            .role("tab")
            .label(word.as_str())
            .help(word.clone())
            .checked(selected)
            .focusable(true)
            .press_on_return()
            .h(30.0)
            .px(if tight { 6.0 } else { 9.0 })
            .pr(if tight { 6.0 } else { 10.0 })
            .gap(if tight { 4.0 } else { 6.0 })
            .center()
            .radius(15.0)
            .hit()
            .shrink();
        if selected {
            tab = tab.fill(color(TEXT));
        }
        tab = tab
            .busy(busy)
            .hover_fill(color(if selected { TEXT } else { HOVER }));
        if busy {
            tab = tab.child(spinner(15.0, ink));
        } else {
            tab = tab.child(glyph(icon, 15.0, ink));
        }
        if compact_tab {
            tab = tab.w(30.0).px(0.0);
        } else {
            tab = tab.child(
                label(
                    word.as_str(),
                    12.0,
                    if selected { 600.0 } else { 500.0 },
                    ink,
                )
                .min_w(0.0)
                .truncate(),
            );
            if unseen > 0 {
                tab = tab.child(
                    row()
                        .min_w(14.0)
                        .h(14.0)
                        .px(3.0)
                        .center()
                        .radius(7.0)
                        .fill(color(TEXT))
                        .child(mono_label(unseen.to_string(), 9.0, 450.0, INK)),
                );
            }
        }
        let tab_id = id;
        tabs = tabs.child(tab.on_press(move |s: &mut State| s.show_desk_tab(tab_id)));
    }
    let header = row()
        .key("desk-palette-drag")
        .w_full()
        .h(48.0)
        .px(9.0)
        .items_center()
        .cursor(rune::Cursor::Grab)
        .hit()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .on_drag(move |s: &mut State, d: &mut rune::Drag, tx| match d.phase {
            rune::Phase::Down => {
                s.desk_drag_active = false;
            }
            rune::Phase::Move => {
                if s.desk_drag_active || d.dx.abs() + d.dy.abs() >= crate::app::DESK_DRAG_THRESHOLD
                {
                    if !s.desk_drag_active {
                        s.desk_begin_palette_drag(geom);
                    }
                    s.desk_move_palette(d.dx, d.dy, viewport, limit, topbar);
                }
            }
            rune::Phase::Up => {
                if s.desk_drag_active {
                    s.desk_finish_palette_drag(window, limit, topbar);
                    if motion_allowed() && !s.desk_palette_detached {
                        tx.animated();
                        tx.motion_curve(desk::settle());
                    }
                }
            }
        })
        .child(tabs);
    panel = panel.child(header);
    let mut body = col()
        .key("desk-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(1.0)
        .py(5.0)
        .corners([0.0, 0.0, 13.0, 13.0])
        .scroll(ScrollSpec::default());
    if motion_allowed() {
        body = body
            .transition(Transition::asymmetric(
                Transition::offset(0.0, 5.0).combined(Transition::opacity()),
                Transition::none(),
            ))
            .transition_motion(Curve::tween(0.26, enter), Anim::INSTANT)
            .enter_delay(0.05);
    }
    if body_fill {
        body = body.fill(color(DESK_BOARD));
    }
    match state.desk_tab.as_str() {
        "tasks" => body = body.child(task_desk::panel(state)),
        "changes" => {
            let mut tasks = state.task_changes().peekable();
            if state.desk_changes.is_empty() && tasks.peek().is_none() {
                body = body.child(desk_empty(
                    &icons::DIFF,
                    &shared_word("gui.ws.no_changes", "No changes this turn"),
                ));
            }
            for change in &state.desk_changes {
                let path = change.path.clone();
                body = body.child(
                    desk_change_row(&path, &path, &change.kind, change.added, change.deleted)
                        .on_press(move |s: &mut State| s.desk_open_change(&path)),
                );
            }
            if tasks.peek().is_some() {
                body = body.child(
                    shared_plain("gui.ws.task_changes", "Task changes", 11.5, 500.0, MUTED)
                        .key("desk-task-changes")
                        .px(11.0)
                        .py(6.0),
                );
                for change in tasks {
                    let key = change.key;
                    let file = change.file;
                    body = body.child(
                        desk_change_row(
                            &key,
                            &file.path,
                            &file.op,
                            file.add.max(0) as u64,
                            file.del.max(0) as u64,
                        )
                        .on_press(move |s: &mut State| s.open_task_change(&key)),
                    );
                }
            }
        }
        _ => {
            let files = state.desk_deliverables.as_deref().unwrap_or(&[]);
            if files.is_empty() {
                body = body.child(desk_empty(
                    &icons::PACKAGE,
                    &shared_word("gui.ws.dlv_none", "Nothing produced yet"),
                ));
            } else {
                for file in files {
                    body = body.child(desk_deliverable_row(file));
                }
            }
        }
    }
    if let Some(status) = &state.desk_status {
        body = body.child(
            label(status.as_str(), 11.5, 450.0, MUTED)
                .px(11.0)
                .py(4.0)
                .wrap_anywhere(),
        );
    }
    panel = panel.child(body.scroll_bar_styled(overlay_bar()));
    let mut corner_shape = rune::Shape::new();
    if geom.detached {
        for (from, to) in [
            ([15.0, 15.0], [3.0, 3.0]),
            ([15.0, 11.0], [11.0, 3.0]),
            ([15.0, 7.0], [7.0, 3.0]),
        ] {
            corner_shape = corner_shape.stroke(vec![from, to], 1.0, color(FAINT));
        }
    } else {
        for (from, to) in [
            ([3.0, 15.0], [15.0, 3.0]),
            ([3.0, 11.0], [11.0, 3.0]),
            ([3.0, 7.0], [7.0, 3.0]),
        ] {
            corner_shape = corner_shape.stroke(vec![from, to], 1.0, color(FAINT));
        }
    }
    let mut handle = el()
        .key("desk-resize")
        .w(18.0)
        .h(18.0)
        .hit()
        .cursor(if geom.detached {
            rune::Cursor::ResizeNwse
        } else {
            rune::Cursor::ResizeNesw
        })
        .on_drag(move |s: &mut State, d: &mut rune::Drag, _| match d.phase {
            rune::Phase::Down => s.desk_begin_palette_resize(geom),
            rune::Phase::Move => {
                s.desk_resize_palette(d.dx, d.dy, bounds, limit, topbar);
            }
            rune::Phase::Up => {
                s.desk_finish_palette_resize(bounds, limit, topbar);
            }
        })
        .child(el().w_full().h_full().shape(corner_shape));
    handle = if geom.detached {
        handle.pin(None, None, Some(0.0), Some(0.0))
    } else {
        handle.pin(Some(0.0), None, None, Some(0.0))
    };
    panel.child(handle)
}

fn desk_pane_view(
    cx: &mut Cx<State>,
    state: &State,
    pane: &DeskPane,
    solo: bool,
    slot: [f32; 4],
    grid: desk::Grid,
) -> El {
    let id = pane.id;
    let segment_padding = if slot[2] < 210.0 { 3.0 } else { 10.0 };
    let drag_start = slot;
    let icon = match pane.kind {
        DeskPaneKind::File => &icons::FILE,
        DeskPaneKind::Change => &icons::DIFF,
        DeskPaneKind::Task | DeskPaneKind::Agent | DeskPaneKind::Instance => &icons::BOT,
    };
    // The pane of an instance is headed by the instance as the list has it
    // now, not by what it was called when the pane opened: a reader who
    // started the instance himself has no name for it until its first
    // message lands. The pane keeps the name it was given for an instance
    // the list has since dropped.
    let instance: Option<InstanceRow> = if pane.kind == DeskPaneKind::Instance {
        state.desk_instance(&pane.agent, &pane.handle).cloned()
    } else {
        None
    };
    let title = match &instance {
        Some(row) => row
            .title
            .clone()
            .or_else(|| row.node_id.clone())
            .filter(|title| !title.trim().is_empty())
            .unwrap_or_else(|| pane.title.clone()),
        None => pane.title.clone(),
    };
    let mut grip = row()
        .key(format!("desk-pane-{id}-drag"))
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .center_y()
        .gap(8.0)
        .child(glyph(icon, 16.0, MUTED))
        .child(
            label(title.as_str(), 12.5, 600.0, TEXT)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    if pane.kind == DeskPaneKind::Task
        && let Some(task) = state.pane_task(pane)
    {
        grip = task_desk::grip(state, task, id);
    }
    if pane.kind == DeskPaneKind::Instance {
        // What the graph it belongs to was dispatched for, and the agent
        // behind it: the pane says which work this is.
        let meta = instance
            .as_ref()
            .and_then(|row| row.run_title.clone())
            .filter(|run| !run.trim().is_empty())
            .map(|run| dotted(&run, &pane.agent))
            .unwrap_or_else(|| pane.agent.clone());
        grip = grip.child(
            label(meta.as_str(), 11.0, 500.0, MUTED)
                .min_w(0.0)
                .truncate(),
        );
        if let Some(clock) = instance.as_ref().and_then(instance_turn_clock) {
            grip = grip.child(
                mono_label(clock.as_str(), 11.0, 600.0, GOLD)
                    .key(format!("desk-pane-{id}-clock"))
                    .help(instance_turn_clock_title(&clock)),
            );
        }
    }
    if grid.draggable() {
        grip = grip
            .hit()
            .cursor(rune::Cursor::Grab)
            .help(crate::i18n::localize("Drag to move the pane".into()))
            .on_drag(move |s: &mut State, d: &mut rune::Drag, tx| grid.drag(s, id, d, tx));
    }
    let mut controls = Vec::new();
    if pane.kind == DeskPaneKind::Task
        && let Some(task) = state.pane_task(pane)
    {
        controls = task_desk::controls(state, task, id, segment_padding);
    }
    if pane.kind == DeskPaneKind::Instance {
        if let Some(chip) = instance_model_chip(state, &pane.agent, &pane.handle, id) {
            controls.push(chip);
        }
        if let Some(chip) = instance_mode_chip(state, &pane.agent, &pane.handle, id) {
            controls.push(chip);
        }
    }
    if pane.kind == DeskPaneKind::Change {
        controls.push(label(
            format!("+{} -{}", pane.added, pane.deleted),
            11.0,
            450.0,
            MUTED,
        ));
    }
    if pane.kind == DeskPaneKind::Change && !pane.path.is_empty() {
        let path = pane.path.clone();
        controls.push(button_tx(
            &format!("desk-pane-{id}-copy"),
            "Copy path",
            false,
            true,
            move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&path, tx),
        ));
    }
    let mut head = row()
        .key(format!("desk-pane-{id}-head"))
        .w_full()
        .center_y()
        .h(if solo { 46.0 } else { 48.0 })
        .gap(2.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(grip);
    let secondary = if slot[2] < 560.0 && !controls.is_empty() {
        let mut line = row().w_full().center_y().gap(8.0).flex_wrap();
        for control in controls {
            line = line.child(control);
        }
        Some(line)
    } else {
        for control in controls {
            head = head.child(control);
        }
        None
    };
    let (expand_icon, expand_label) = if solo {
        (
            &icons::RESTORE_PANE,
            shared_word("gui.ws.restore_panel", "Exit full window"),
        )
    } else {
        (
            &icons::EXPAND_PANE,
            shared_word("gui.ws.expand_panel", "Expand to full window"),
        )
    };
    let close_label = shared_word("gui.close", "Close");
    head = head
        .child(
            ghost_icon(
                &format!("desk-pane-{id}-solo"),
                expand_icon,
                &expand_label,
                &expand_label,
                true,
                move |s: &mut State| s.desk_toggle_solo(id),
            )
            .radius(7.0)
            .hover_fill(color(HOVER)),
        )
        .child(
            ghost_icon(
                &format!("desk-pane-{id}-close"),
                &icons::CLOSE,
                &close_label,
                &close_label,
                true,
                move |s: &mut State| s.desk_close_pane(id),
            )
            .radius(7.0)
            .hover_fill(color(HOVER)),
        );
    let mut composer: Option<El> = None;
    let body = if pane.kind == DeskPaneKind::Task {
        task_desk::body(state, pane, solo, cx, slot)
    } else if pane.kind == DeskPaneKind::Instance {
        let mut conversation = col().w_full().gap(6.0);
        if let Some(menu) = instance_model_menu(state, &pane.agent, &pane.handle) {
            conversation = conversation.child(menu);
        }
        if let Some(menu) = instance_mode_menu(state, &pane.agent, &pane.handle) {
            conversation = conversation.child(menu);
        }
        match state.desk_instance_turns.get(&id) {
            Some(turns) if !turns.is_empty() => {
                for (index, turn) in turns.iter().enumerate() {
                    conversation = conversation.child(instance_turn_row(state, turn, index));
                }
            }
            Some(_) => {
                conversation = conversation.child(label(
                    "This instance has not said anything yet.",
                    12.0,
                    500.0,
                    MUTED,
                ));
            }
            None => {
                conversation = conversation.child(label(
                    if pane.loading {
                        "Loading the conversation..."
                    } else if !pane.body.trim().is_empty() {
                        pane.body.as_str()
                    } else {
                        "No conversation loaded."
                    },
                    12.0,
                    500.0,
                    MUTED,
                ));
            }
        }
        if instance.as_ref().is_some_and(|row| row.resumable) {
            composer = Some(desk_instance_composer(
                state,
                id,
                &pane.agent,
                &pane.handle,
                &title,
            ));
        }
        conversation
    } else if pane.loading {
        label("Loading...", 12.5, 500.0, MUTED)
    } else if pane.kind == DeskPaneKind::Change {
        // The change's own header: the path it sits at, and the actions that
        // act on it, the way a file pane carries them.
        let path = pane.path.clone();
        let reveal = path.clone();
        let open = path.clone();
        let copy = path.clone();
        let show = path.clone();
        let open_label = open_title(state, &pane.path);
        col()
            .w_full()
            .gap(6.0)
            .child(
                mono_label(path.as_str(), 11.0, 450.0, MUTED)
                    .w_full()
                    .truncate(),
            )
            .child(
                row()
                    .w_full()
                    .gap(8.0)
                    .flex_wrap()
                    .center_y()
                    .child(caption_button(
                        &format!("desk-pane-{id}-change-file"),
                        "Show file",
                        true,
                        move |s: &mut State| s.desk_open_path(&show),
                    ))
                    .child(button_tx(
                        &format!("desk-pane-{id}-change-copy"),
                        "Copy path",
                        false,
                        true,
                        move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&copy, tx),
                    ))
                    .child(caption_button(
                        &format!("desk-pane-{id}-change-reveal"),
                        reveal_label(&state.host_platform).as_str(),
                        true,
                        move |s: &mut State| s.reveal_file(reveal.clone()),
                    ))
                    .child(caption_button(
                        &format!("desk-pane-{id}-change-open"),
                        open_label.as_str(),
                        true,
                        move |s: &mut State| s.open_file(open.clone()),
                    )),
            )
            .child(if pane.body.trim().is_empty() {
                label("No diff was captured for this change.", 12.0, 500.0, MUTED)
            } else {
                diff_body(&pane.body, 400)
            })
    } else if pane.kind == DeskPaneKind::File {
        // The file's own header: the path it sits at, and the actions that
        // act on it, the way the workspace preview carries them.
        let path = pane.path.clone();
        let reveal = path.clone();
        let open = path.clone();
        let copy = path.clone();
        let rendered = is_markdown(&pane.path) || is_json(&pane.path);
        let open_label = open_title(state, &pane.path);
        let rendered_label = shared_word("gui.ws.file_rendered", "Rendered");
        let source_label = shared_word("gui.ws.file_source", "Source");
        col()
            .w_full()
            .gap(6.0)
            .child(
                row()
                    .w_full()
                    .gap(8.0)
                    .center_y()
                    .flex_wrap()
                    .child(
                        mono_label(path.as_str(), 11.0, 450.0, MUTED)
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    )
                    .child(if rendered {
                        segmented_control(
                            &format!("desk-pane-{id}-view-mode"),
                            vec![
                                segmented_item(
                                    &format!("desk-pane-{id}-rendered"),
                                    rendered_label.as_str(),
                                    !state.file_source,
                                    None,
                                    |s: &mut State| s.set_file_source(false),
                                )
                                .px(segment_padding),
                                segmented_item(
                                    &format!("desk-pane-{id}-source"),
                                    source_label.as_str(),
                                    state.file_source,
                                    None,
                                    |s: &mut State| s.set_file_source(true),
                                )
                                .px(segment_padding),
                            ],
                        )
                    } else {
                        col()
                    })
                    .child(button_tx(
                        &format!("desk-pane-{id}-copy"),
                        "Copy path",
                        false,
                        true,
                        move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&copy, tx),
                    ))
                    .child(caption_button(
                        &format!("desk-pane-{id}-reveal"),
                        reveal_label(&state.host_platform).as_str(),
                        true,
                        move |s: &mut State| s.reveal_file(reveal.clone()),
                    ))
                    .child(caption_button(
                        &format!("desk-pane-{id}-open"),
                        open_label.as_str(),
                        true,
                        move |s: &mut State| s.open_file(open.clone()),
                    )),
            )
            .child(file_body(
                state,
                &pane.path,
                &pane.body,
                state.file_source,
                true,
            ))
    } else {
        text(pane.body.as_str())
            .color(color(TEXT))
            .font(TextStyle::new(12.5, 450.0).lh(19.0))
            .wrap_anywhere()
            .selectable(true)
    };
    let mut card = col()
        .key(format!("desk-pane-{id}"))
        .px(if solo { 16.0 } else { 11.0 })
        .pb(10.0)
        .gap(6.0)
        .fill(color(INK))
        .child(head);
    if !solo {
        card = card
            .radius(14.0)
            .clip_rounded(14.0)
            .border_sides([1.0; 4], color(LINE))
            .box_shadow(shadow(8.0, 28.0, 0.0, color(SH_SOFT)))
            .box_shadow(shadow(1.0, 3.0, 0.0, color(RING)));
    }
    if let Some(line) = secondary {
        card = card.child(line.key(format!("desk-pane-{id}-secondary")));
    }
    card = card.child(if pane.kind == DeskPaneKind::Task {
        body
    } else {
        col()
            .w_full()
            .grow(1.)
            .min_h(0.)
            .scroll(ScrollSpec::default())
            .child(body)
    });
    if let Some(composer) = composer {
        card = card.child(composer);
    }
    if !solo && state.desk_panes.len() > 4 {
        let resize = row()
            .key(format!("desk-pane-{id}-resize"))
            .w_full()
            .h(10.0)
            .justify_center()
            .center_y()
            .hit()
            .cursor(rune::Cursor::ResizeNwse)
            .help(crate::i18n::localize("Drag to resize the pane".into()))
            .child(el().w(36.0).h(3.0).radius(1.5).fill(color(RULE)))
            .on_drag(move |s: &mut State, d: &mut rune::Drag, _| {
                if d.phase == rune::Phase::Down {
                    d.set_data_rect(drag_start);
                } else {
                    let start = d.data_rect();
                    s.desk_resize_pane(id, start, d.dx, d.dy);
                    if d.phase == rune::Phase::Up {
                        s.desk_finish_drag();
                    }
                }
            });
        card = card.child(resize);
    }
    card = card
        .on_press(move |s: &mut State| s.desk_set_active(id))
        .role("group");
    card.absolute(slot[0], slot[1]).w(slot[2]).h(slot[3])
}

/// The box a reader talks to the instance a desk pane holds. Each pane keeps
/// its own: two instances can be open at once, and each has its own words.
fn desk_instance_composer(
    state: &State,
    pane_id: u64,
    agent: &str,
    handle: &str,
    name: &str,
) -> El {
    let running =
        state
            .subagent_instance_running
            .as_ref()
            .is_some_and(|(running_agent, running_handle)| {
                running_agent == agent && running_handle == handle
            });
    let title = crate::i18n::shared_fill("gui.ws.instance_say_hint", &[("name", name)]);
    let placeholder = title.clone();
    let empty = TextEdit::new("");
    let edit = state.desk_instance_input.get(&pane_id).unwrap_or(&empty);
    let editor = text_input(edit, TextStyle::new(12.5, 450.0).lh(18.0))
        .key(format!("desk-instance-input-{pane_id}"))
        .label(title)
        .w_full()
        .min_h(40.0)
        .px(8.0)
        .py(5.0)
        .color(color(TEXT))
        .placeholder(placeholder, color(MUTED))
        .reveal_caret_on_focus(true)
        .on_edit(move |s: &mut State| {
            s.desk_instance_input
                .entry(pane_id)
                .or_insert_with(|| TextEdit::new(""))
        })
        .on_submit({
            let agent = agent.to_owned();
            let handle = handle.to_owned();
            move |s: &mut State, _| s.send_to_desk_instance(pane_id, &agent, &handle)
        });
    let mut actions = row().w_full().gap(8.0).center_y();
    let tray_open = state
        .instance_attach
        .get(&(agent.to_owned(), handle.to_owned()))
        .is_some_and(|entry| entry.open);
    actions = actions.child(button(
        &format!("desk-instance-attach-{pane_id}"),
        "Path",
        tray_open,
        true,
        {
            let agent = agent.to_owned();
            let handle = handle.to_owned();
            move |s: &mut State| s.toggle_instance_attach(&agent, &handle)
        },
    ));
    if running {
        actions = actions
            .child(
                label("The instance is answering.", 11.5, 500.0, GOLD)
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap_anywhere(),
            )
            .child(button(
                &format!("desk-instance-stop-{pane_id}"),
                "Stop",
                false,
                true,
                {
                    let agent = agent.to_owned();
                    let handle = handle.to_owned();
                    move |s: &mut State| s.stop_subagent_instance_turn(&agent, &handle)
                },
            ));
    } else {
        actions = actions.child(
            label(
                "Enter sends this message to the instance.",
                11.0,
                450.0,
                MUTED,
            )
            .grow(1.0)
            .min_w(0.0)
            .wrap_anywhere(),
        );
    }
    let ready = state
        .desk_instance_input
        .get(&pane_id)
        .is_some_and(|edit| !edit.text.trim().is_empty())
        || !state.instance_files(agent, handle).is_empty();
    actions = actions.child(button(
        &format!("desk-instance-send-{pane_id}"),
        "Send",
        true,
        ready,
        {
            let agent = agent.to_owned();
            let handle = handle.to_owned();
            move |s: &mut State| s.send_to_desk_instance(pane_id, &agent, &handle)
        },
    ));
    let mut composer = col()
        .key(format!("desk-instance-composer-{pane_id}"))
        .w_full()
        .gap(6.0);
    if let Some(queue) =
        instance_queue_view(state, agent, handle, &format!("desk-instance-{pane_id}"))
    {
        composer = composer.child(queue);
    }
    composer = composer.child(editor);
    if let Some(tray) =
        instance_attach_view(state, agent, handle, &format!("desk-instance-{pane_id}"))
    {
        composer = composer.child(tray);
    }
    composer.child(actions)
}

pub fn build(state: &State, cx: &mut Cx<State>) -> El {
    cx.labelled_buttons_keep_text();
    cx.press_on_return();
    cx.press_on_space_release();
    crate::i18n::set_language(&state.language);
    let (width, height) = cx.window_size();
    let safe_area = cx.safe_area();
    let layout = Layout::new(width, height, safe_area, cx.keyboard_inset());
    let light = crate::app::theme_is_light(state.theme, cx.system_dark());
    LIGHT.store(light, Ordering::Relaxed);
    cx.focus_ring(1.0, -1.0, color(FOCUS_WARM));
    MOTION.store(
        state.motion_allowed(cx.is_reduced_motion()),
        Ordering::Relaxed,
    );
    let mut layer = notice_layer(state, light);
    // The upgrade stands over the page: the shade is the window's own.
    if let Some(shade) = upgrade_shade(state, width) {
        layer.push(shade);
    }
    // And the failure stands over the upgrade, the way the web client's does.
    if let Some(bar) = failure_bar(state) {
        layer.push(bar);
    }
    if layout.narrow() && phone_tabs_visible(state) {
        if layout.shows_tab_bar(state) {
            layer.push(phone_tabs(state, layout));
        }
        layer.extend(phone_nav_drawer(state, layout));
    }
    let mut page = if state.preview_page.is_some() {
        preview_window_page(state, layout.width)
    } else if let Some(lightbox) = &state.lightbox {
        // The picture is over everything else, the way the web client's is.
        lightbox_preview(state, lightbox, cx)
    } else if state.export_open {
        layer.push(export::export_page(state, layout));
        main_window(state, cx, layout)
    } else if state.onboard_open {
        let (page, lang) = onboard::onboard_page(state, layout);
        layer.extend(lang);
        page
    } else if state.trajectory_open {
        trajectory_view::trajectory_page(state, cx, layout)
    } else if state.extagents_open {
        let page = hub::hub_page(state, layout);
        layer.extend(hub::hub_overlays(state, layout, cx));
        page
    } else if state.knowledge_open {
        knowledge_page(state, layout, &mut layer, cx)
    } else if state.memory_open {
        memory_page(state, layout)
    } else if state.tasks_open {
        tasks_page(state, cx)
    } else if state.skills_open {
        skills_page(state, layout)
    } else {
        // The answer's own menu hangs over the window it belongs to.
        layer.extend(ctx_menu_layer(state, light));
        // And a conversation row's menu, anchored to its button.
        layer.extend(session_menu_layer(state, light));
        // So does the context card, above the chip that opened it.
        layer.extend(context_card_layer(state, light));
        layer.extend(turn_nav_tip_layer(state, light));
        // And the conversation's menu, at the end of the header.
        layer.extend(conversation_menu_layer(state, light));
        // And the fault that stands over the conversation.
        if state.memory_fault.is_some() && state.selected.is_some() {
            layer.push(memory_banner(state));
        }
        // And the way back to the newest message, over the transcript.
        if state.away_from_tail && state.selected.is_some() {
            layer.push(jump_pill());
        }
        // And the way back up to the question above, under the header.
        if state.selected.is_some() {
            if let Some(pill) = up_pill(state, cx) {
                layer.push(pill);
            }
        }
        if state.model_picker_open {
            layer.push(
                el().key("composer-model-picker")
                    .absolute(0.0, 0.0)
                    .w_full()
                    .h_full()
                    .on_press(State::close_model_picker),
            );
            layer.push(
                pop_overlay(model_picker(state))
                    .max_w((layout.width - 32.0).max(0.0))
                    .anchored_fit("model-chip", rune::Side::Top, rune::Align::End, 6.0)
                    .anchored_margin(12.0)
                    .anchored_flip_align(false)
                    .on_mount(|_: &mut State, tx| tx.focus("model-search", false)),
            );
        }
        main_window(state, cx, layout)
    };
    if state.settings_open && state.upgrade_card.is_none() {
        layer.push(settings_modal(state, layout));
        layer.extend(settings_overlays(state, layout.width));
    }
    if state.find_open && state.upgrade_card.is_none() {
        layer.push(search_dialog(state, layout));
    }
    if let Some(dialog) = app_confirm_dialog(state, layout.width) {
        layer.push(dialog);
    }
    if state.skills_open {
        layer.extend(skills_overlays(state, layout));
    }
    if state.lightbox.is_none()
        && full_page_open(state)
        && (layout.narrow() || layout.keyboard > 0.5)
    {
        let bottom = if layout.keyboard > 0.5 {
            layout.safe_bottom.max(layout.keyboard) + 8.0
        } else if layout.shows_tab_bar(state) {
            layout.safe_bottom + PHONE_TAB_BAR_MARGIN + PHONE_TAB_BAR_HEIGHT + PHONE_TAB_BAR_MARGIN
        } else {
            layout.safe_bottom
        };
        page = col()
            .w_full()
            .h_full()
            .pt(layout.safe_top)
            .pl(layout.safe_left)
            .pr(layout.safe_right)
            .pb(bottom)
            .child(page);
    }
    rune_kit::root(page, layer)
}

/// The window a conversation lives in: the rail, the transcript and the
/// composer.
/// The conversation's menu at the end of the header: the button that
/// opens it, and the anchor the menu hangs from.
fn conversation_menu(state: &State) -> El {
    let kit = raven_kit(light_mode());
    let button = icon_button(
        "conversation-menu",
        &icons::MORE_VERTICAL,
        &shared_word("gui.export.more", "More"),
        false,
        state.selected.is_some(),
        State::toggle_export_menu,
    );
    rune_kit::Menu::new("conversation-menu")
        .label(shared_word("gui.export.more", "More"))
        .trigger(button)
        .open(state.export_menu_open)
        .build_trigger(&kit)
}

/// The conversation's menu: what the reader can do with the conversation
/// besides reading it.
fn conversation_menu_layer(state: &State, light: bool) -> Vec<El> {
    let mut layer = Vec::new();
    if !state.export_menu_open {
        return layer;
    }
    let kit = raven_kit(light);
    let menu = rune_kit::Menu::new("conversation-menu")
        .label(shared_word("gui.export.more", "More"))
        .item(
            rune_kit::MenuItem::new(shared_word("gui.export.menu_export", "Export"))
                .key("conversation-menu-export")
                .icon(&icons::DOWNLOAD)
                .on_select(|s: &mut State| s.open_export_flow("export")),
        )
        .item(
            rune_kit::MenuItem::new(shared_word("gui.export.menu_report", "Report a problem"))
                .key("conversation-menu-report")
                .icon(&icons::INFO)
                .on_select(|s: &mut State| s.open_export_flow("report")),
        )
        .open(true)
        .placement(rune_kit::Placement::BottomEnd)
        .gutter(6.0)
        .on_close(|s: &mut State| s.close_export_menu());
    menu.build_overlay(&kit, &mut layer);
    layer
}

/// The conversation's name in the window's header: the heading is the
/// control, the way the web client's is. A reader who presses it is asking
/// to rename the conversation, and the name becomes a field.
fn session_title(state: &State, title: &str) -> El {
    let editable = state.selected.is_some() && state.can_rename();
    let control = el()
        .key("session-title")
        .shrink()
        .min_w(0.0)
        .role("button")
        .label(title)
        .focusable(editable)
        .child(
            label(title, FS_TITLE, 500.0, TEXT)
                .text_shadow(0.0, 0.0, 9.0, color(TOPBAR_HALO))
                .shrink()
                .truncate(),
        );
    if editable {
        control
            .cursor(rune::Cursor::Pointer)
            .on_press(State::begin_rename)
    } else {
        control
    }
}

/// The desk's button in the window's header: the mark, the caption, and a
/// badge that counts what has arrived unread. The rest of what the desk is
/// doing is in the button's name, the way the web client's chip says it.
fn desk_button(state: &State, compact: bool) -> El {
    let caption = if state.desk_palette_visible() {
        shared_word("gui.collapse_ws", "Collapse workspace")
    } else {
        shared_word("gui.workspace", "Workspace")
    };
    let name = state.desk_button_name();
    let unseen = state.desk_unread_count();
    let (bg, hover, ink) = if state.desk_palette_visible() {
        (GO, GO_HOVER, GO_INK)
    } else {
        (PANEL, WASH, TEXT)
    };
    let mut control = row()
        .key("desk-toggle")
        .role("button")
        .label(name.as_str())
        .focusable(true)
        .h(36.0)
        .px(if compact { 10.0 } else { 13.0 })
        .gap(if compact { 4.0 } else { 7.0 })
        .center()
        .radius(CTL_R)
        .fill(color(bg))
        .hover_fill(color(hover))
        .press_fill(color(if state.desk_palette_visible() {
            GO_PRESS
        } else {
            SELECTED
        }))
        .press_scale(0.97)
        .child(glyph(&icons::DESK, 15.0, ink));
    if !compact {
        control = control.child(label(caption.as_str(), 13.0, 600.0, ink));
    }
    if unseen > 0 {
        let count = format!("+{unseen}");
        control = control.child(
            el().key("desk-badge")
                .label(count.as_str())
                .h(18.0)
                .px(6.0)
                .center()
                .radius(9.0)
                .fill(color(GOLD))
                .child(mono_label(count.as_str(), 10.5, 700.0, BASE)),
        );
    }
    control.help(name).on_press(State::toggle_desk)
}

fn workspace_pane_open(state: &State) -> bool {
    state.workspace_open || state.browser_open || state.subagents_open
}

fn view_switch(chat_active: bool, narrow: bool) -> El {
    let (width, height) = if narrow { (34.0, 30.0) } else { (28.0, 24.0) };
    let button = |active: bool| {
        let control = row()
            .role("button")
            .checked(active)
            .focusable(true)
            .focus_ring(2.0, -2.0, color(AMBER))
            .size(width, height)
            .center()
            .radius(CARD_R)
            .hover_fill(color(HOVER));
        if active {
            control.fill(color(PAPER)).shadow(1.0, 2.0, color(RING_2))
        } else {
            control
        }
    };
    let chat_label = shared_word("gui.trajectory.back", "Session");
    let traj_label = shared_word("gui.trajectory.show", "Trajectory");
    let chat_btn = button(chat_active)
        .key("chat-view-btn")
        .label(chat_label.as_str())
        .help(chat_label)
        .child(glyph(
            &icons::BUBBLE_CHAT,
            15.0,
            if chat_active { TEXT } else { MUTED },
        ))
        .on_press(State::close_trajectory);
    let traj_btn = button(!chat_active)
        .key("traj-view-btn")
        .label(traj_label.as_str())
        .help(traj_label)
        .child(glyph(
            &icons::TRAJECTORY,
            15.0,
            if chat_active { MUTED } else { TEXT },
        ))
        .on_press(State::open_trajectory);
    row()
        .key("view-switch")
        .role("group")
        .label(shared_word("gui.nav.tabs", "Views"))
        .padding(2.0)
        .fill(color(HOVER))
        .radius(14.0)
        .gap(2.0)
        .center_y()
        .child(chat_btn)
        .child(traj_btn)
}

fn observe_workspace_layout(el: El, layout: Layout) -> El {
    el.on_layout_tx(move |s: &mut State, _, _| {
        let rail = if !layout.narrow() && s.rail_open {
            s.rail_width
        } else {
            0.0
        };
        s.sync_workspace_layout(layout.width, rail);
    })
}

/// The grip on the workspace column's edge: the reader drags it to make the
/// column wider or narrower, the way the web client's workspace grip works.
fn workspace_grip(state: &State, layout: Layout) -> El {
    let width = layout.workspace_width(state);
    let seam = (layout.width - layout.safe_right - width).max(0.0);
    let start = state.ws_width;
    let window_width = layout.width;
    let rail = if state.rail_open {
        state.rail_width
    } else {
        0.0
    };
    let fade = Anim::new(Curve::tween(
        if motion_allowed() { 0.14 } else { 0.0 },
        Easing::EASE,
    ));
    let label = shared_word("gui.resize_ws", "Drag to resize the workspace");
    row()
        .key("ws-grip")
        .role("separator")
        .orientation(rune::Orientation::Vertical)
        .label(label.as_str())
        .help(label)
        .focusable(true)
        .absolute(seam - 3.0, 0.0)
        .w(6.0)
        .h_full()
        .justify_center()
        .hit()
        .hover_group()
        .cursor(rune::Cursor::ResizeE)
        .child(
            el().w(2.0)
                .h_full()
                .fill(color(TEXT))
                .group_opacity(if state.ws_drag_active { 0.55 } else { 0.0 }, 0.55)
                .group_motion(fade, fade),
        )
        .on_key(
            move |s: &mut State, event: &rune::KeyEvent, _tx: &mut rune::Tx| {
                let step = if event.mods.shift { 40.0 } else { 10.0 };
                match event.key {
                    rune::Key::Left => {
                        s.nudge_workspace(step, window_width, rail);
                        true
                    }
                    rune::Key::Right => {
                        s.nudge_workspace(-step, window_width, rail);
                        true
                    }
                    _ => false,
                }
            },
        )
        .on_drag(move |s: &mut State, d: &mut rune::Drag, _| {
            if d.phase == rune::Phase::Down {
                s.ws_drag_active = true;
                d.set_data_rect([start, 0.0, 0.0, 0.0]);
            } else {
                let start = d.data_rect()[0];
                s.resize_workspace(start, d.dx, window_width, rail);
                if d.phase == rune::Phase::Up || d.cancelled() || d.escaped() {
                    s.finish_workspace_resize();
                    s.ws_drag_active = false;
                }
            }
        })
}

fn workspace_pane(state: &State, layout: Layout) -> El {
    let width = layout.workspace_width(state);
    let changes_label = shared_word("gui.ws.changes", "Diff");
    let files_label = shared_word("gui.skillsTools.hub.files", "Files");
    let browser_label = shared_word("gui.ws.browser", "Browser");
    let agents_label = shared_word("gui.ws.agents", "Subagents");
    let tabs = segmented_control(
        "workspace-tabs",
        vec![
            workspace_tab(
                "workspace-tab-changes",
                changes_label.as_str(),
                state.workspace_open && state.workspace_tab == "changes",
                &icons::DIFF,
                |s: &mut State| {
                    s.open_workspace();
                    s.workspace_show_tab("changes");
                },
            ),
            workspace_tab(
                "workspace-tab-files",
                files_label.as_str(),
                state.workspace_open && state.workspace_tab != "changes",
                &icons::FOLDER,
                |s: &mut State| {
                    s.open_workspace();
                    s.workspace_show_tab("files");
                },
            ),
            workspace_tab(
                "ws-tab-browser",
                browser_label.as_str(),
                state.browser_open,
                &icons::BROWSER,
                State::open_browser,
            ),
            workspace_tab(
                "ws-tab-agents",
                agents_label.as_str(),
                state.subagents_open,
                &icons::AGENTS,
                State::open_subagents,
            ),
        ],
    )
    .role("tablist")
    .grow(1.0)
    .min_w(0.0);
    let close_label = shared_word("gui.collapse_ws", "Collapse workspace");
    let close = row()
        .key("ws-close")
        .role("button")
        .label(close_label.as_str())
        .focusable(true)
        .size(28.0, 28.0)
        .center()
        .radius(8.0)
        .hover_fill(color(WASH))
        .help(close_label)
        .child(glyph(&icons::CLOSE, 16.0, MUTED))
        .on_press(State::toggle_workspace_pane);
    let header = row()
        .key("ws-top")
        .w_full()
        .h(54.0)
        .px(10.0)
        .gap(8.0)
        .center_y()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(RULE))
        .child(tabs)
        .child(close);
    let body = if state.browser_open {
        browser_page(state)
    } else if state.subagents_open {
        hub_subagents::subagents_panel(state)
    } else if !state.workspace_picked {
        workspace_launch()
    } else {
        workspace_page(state, layout)
    };
    let pane = col()
        .key("ws-pane")
        .w(width)
        .h_full()
        .gap(0.0)
        .fill(color(BASE))
        .border_sides([0.0, 0.0, 0.0, 1.0], color(RULE))
        .pl(1.0)
        .child(header)
        .child(body);
    observe_workspace_layout(pane, layout)
}

fn main_window(state: &State, cx: &mut Cx<State>, layout: Layout) -> El {
    let hover_none = cx.hover_none();
    let narrow = layout.narrow();
    if narrow && workspace_pane_open(state) {
        return workspace_pane(state, layout);
    }
    if !narrow && workspace_pane_open(state) && layout.width <= SPLIT_COMPACT {
        return workspace_takeover(state, cx, layout);
    }
    let composer_limit = (layout.visible_height() * 0.5).max(crate::app::COMPOSER_HEIGHT);
    let title = match (&state.selected, &state.draft) {
        (Some(session), _) => session.label(),
        (None, Some(_)) => crate::i18n::localize("New session".into()),
        (None, None) => crate::i18n::localize("Sessions".into()),
    };
    let mut heading = row()
        .shrink()
        .gap(if narrow { 6.0 } else { 10.0 })
        .center_y()
        .min_w(0.0);
    if narrow {
        heading = heading
            .child(icon_button(
                "phone-nav-open",
                &icons::SESSIONS,
                "Open navigation",
                false,
                true,
                State::open_navigation,
            ))
            .grow(1.0);
    }
    let fresh = is_fresh(state);
    if fresh {
        heading = heading.child(el().key("title-fresh").size(0.0, 0.0));
    } else if state
        .selected
        .as_ref()
        .is_some_and(|s| state.session_is_naming(&s.id))
    {
        heading = heading.child(naming_bar("title-naming".to_owned(), 180.0, 14.0));
    } else if state.renaming.is_some() {
        // The name is edited where the name is shown: the heading gives way
        // to a field, the way the web client's heading does.
        let rename = text_input(&state.rename, TextStyle::new(15.0, 600.0).lh(20.0))
            .key("title-rename")
            .label(crate::i18n::localize("Session title".into()))
            .w(if narrow {
                (layout.width - 132.0).max(120.0)
            } else {
                340.0
            })
            .h(36.0)
            .px(9.0)
            .radius(CTL_R)
            .color(color(TEXT))
            .border_sides([1.0; 4], color(GOLD))
            .on_edit(|s: &mut State| &mut s.rename)
            .on_submit(|s: &mut State, _| s.commit_rename())
            .on_input_key(|s: &mut State, event: &rune::KeyEvent, _| {
                if s.rename.is_composing() {
                    return false;
                }
                if event.key == rune::Key::Escape {
                    s.cancel_rename();
                    true
                } else {
                    false
                }
            });
        heading = heading.child(rename);
    } else {
        heading = heading.child(session_title(state, title.as_str()));
    }
    if !fresh
        && !narrow
        && layout.chat_width(state) >= 490.0
        && let Some(tag) = workdir_tag(state)
    {
        heading = heading.child(tag);
    }
    let mut header = row()
        .key("chat-header")
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .h(layout.topbar())
        .center_y()
        .justify_between()
        .pl(20.0 + layout.safe_left)
        .pr(16.0 + layout.safe_right)
        .pt(layout.safe_top)
        .child(header_glass())
        .child(
            el().absolute(0.0, 0.0)
                .w_full()
                .h_full()
                .fill(color(TOPBAR_TINT))
                .mask_linear(
                    std::f32::consts::PI,
                    [
                        (0.0, 1.0),
                        (0.34, 0.82),
                        (0.62, 0.5),
                        (0.84, 0.2),
                        (1.0, 0.0),
                    ],
                ),
        )
        .child(heading);
    let mut header_actions = row().gap(if narrow { 6.0 } else { 8.0 }).center_y();
    let compact_header = narrow || layout.chat_width(state) < 490.0;
    if state.selected.is_some() {
        header_actions = header_actions.child(view_switch(true, narrow));
    }
    header_actions = header_actions.child(desk_button(state, compact_header));
    let ws_open = workspace_pane_open(state);
    let ws_label = shared_word(
        if ws_open {
            "gui.collapse_ws"
        } else {
            "gui.expand_ws"
        },
        if ws_open {
            "Collapse workspace"
        } else {
            "Expand workspace"
        },
    );
    header_actions = header_actions.child(
        row()
            .key("ws-toggle")
            .role("button")
            .label(ws_label.as_str())
            .expanded(ws_open)
            .focusable(true)
            .size(36.0, 36.0)
            .center()
            .radius(8.0)
            .hover_fill(color(WASH))
            .help(ws_label)
            .child(glyph(
                &icons::WS_TOGGLE,
                16.0,
                if ws_open { TEXT } else { MUTED },
            ))
            .on_press(State::toggle_workspace_pane),
    );
    if !narrow && !state.rail_open {
        // The rail folded away leaves nothing behind it, so the button that
        // brings it back stands in the window's own header.
        header_actions = header_actions.child(icon_button(
            "rail-expand",
            &icons::SESSIONS,
            "Expand sidebar",
            false,
            true,
            State::expand_rail,
        ));
    }
    if !state.reads_imported() {
        header_actions = header_actions.child(conversation_menu(state));
    }
    if state.connection == Connection::Offline {
        header_actions = header_actions.child(button_with_icon(
            "reconnect",
            &icons::RELOAD,
            "Reconnect",
            true,
            true,
            |s| {
                s.dispatch(Action::Reconnect);
            },
        ));
    }
    header = header.child(header_actions);
    let conversation = row().w_full().grow(1.0).min_h(0.0);
    let mut main = col()
        .role("main")
        .h(layout.height)
        .grow(1.0)
        .min_w(0.0)
        .items_center()
        .child(
            conversation
                .child(transcript(state, layout))
                .child(turn_nav(state, cx)),
        )
        .child(header);
    if fresh
        && layout.keyboard <= 0.5
        && layout.chat_width(state) > 280.0
        && layout.visible_height() > 440.0
    {
        let dock_height = cx
            .layout_size("composer-area")
            .map_or(190.0, |size| size[1]);
        let available =
            layout.visible_height() - layout.bottom_inset() - layout.topbar() - dock_height;
        main = main.child(welcome(state, layout, available));
    }
    main = main.child(composer(state, composer_limit, layout, hover_none));
    if fresh && layout.keyboard <= 0.5 && layout.visible_height() > 440.0 {
        main = main.child(el().key("fresh-spacer").grow(1.0).min_h(0.0).a11y_hidden());
    }
    main = main
        .pl(layout.safe_left)
        .pr(layout.safe_right)
        .pb(layout.bottom_inset());
    let main = observe_workspace_layout(main, layout);
    let mut root = row()
        .key("raven-window")
        .w_full()
        .h_full()
        .child(wash(layout));
    if !narrow && state.rail_open {
        root = root.child(rail(state, state.rail_width, layout, false));
    }
    root = root
        .child(main.mr(desk::reserve(state, layout)))
        .on_drop_file_handles(
            |s: &mut State, files: &[rune::FileHandle], _tx: &mut rune::Tx| {
                if let Some(sender) = s.commands.clone() {
                    crate::picker::upload_handles(sender, files);
                }
            },
        )
        .on_drop_hover(|s: &mut State, over, _tx: &mut rune::Tx| s.drop_active = over);
    if !narrow && state.rail_open {
        root = root.child(rail_grip(state));
    }
    if workspace_pane_open(state) {
        root = root.child(workspace_pane(state, layout));
        if !narrow && layout.width > SPLIT_COMPACT {
            root = root.child(workspace_grip(state, layout));
        }
    }
    if state.desk_open {
        if !state.desk_panes.is_empty() {
            root = root.child(desk::panes(state, layout, cx));
        }
        if state.desk_palette_visible() {
            let composer_h = cx
                .layout_size("composer-area")
                .map(|size| size[1])
                .unwrap_or(110.0);
            root = root.child(desk_palette(state, layout, composer_h));
        }
    }
    observe_workspace_layout(root, layout)
}

/// The workspace column taking the split on a window too narrow to hold it
/// beside the chat: the rail keeps its place, the chat steps out.
fn workspace_takeover(state: &State, cx: &mut Cx<State>, layout: Layout) -> El {
    let mut root = row()
        .key("raven-window")
        .w_full()
        .h_full()
        .child(wash(layout));
    if state.rail_open {
        root = root.child(rail(state, state.rail_width, layout, false));
    }
    root = root.child(workspace_pane(state, layout));
    if state.rail_open {
        root = root.child(rail_grip(state));
    }
    if state.desk_open {
        if !state.desk_panes.is_empty() {
            root = root.child(desk::panes(state, layout, cx));
        }
        if state.desk_palette_visible() {
            let composer_h = cx
                .layout_size("composer-area")
                .map(|size| size[1])
                .unwrap_or(110.0);
            root = root.child(desk_palette(state, layout, composer_h));
        }
    }
    observe_workspace_layout(root, layout)
}

/// The picture opened on its own: it fills the window, and the shade
/// around it puts it away.
fn lightbox_preview(state: &State, lightbox: &Lightbox, cx: &mut Cx<State>) -> El {
    let kit = raven_kit(light_mode());
    let (width, height) = cx.window_size();
    let (natural_width, natural_height) = lightbox.pixels.size();
    let name = lightbox.name.clone();
    let image = el()
        .key("lightbox-image")
        .label(name.as_str())
        .pixels(&lightbox.pixels);
    rune_kit::Preview::new(
        |s: &mut State| &mut s.lightbox_zoom,
        [natural_width as f32, natural_height as f32],
        image,
    )
    .on_close(|s: &mut State, _tx: &mut rune::Tx| s.close_lightbox())
    .labels(
        crate::i18n::localize("Zoom out".into()),
        crate::i18n::localize("Fit to the window".into()),
        crate::i18n::localize("Zoom in".into()),
        shared_word("gui.img.close", "Close the image"),
    )
    .build(
        &state.lightbox_zoom,
        &kit,
        [width, height],
        cx.system_reduced_motion(),
    )
}

/// The notices: what an action did, said once, in the corner the reader
/// is not writing in.
fn notice_layer(state: &State, light: bool) -> Vec<El> {
    let mut layer = Vec::new();
    if state.notices.is_empty() {
        return layer;
    }
    let kit = raven_kit(light);
    let mut region = rune_kit::ToastRegion::new();
    let undo = shared_word("gui.undo", "Undo");
    for notice in &state.notices {
        let mut toast = rune_kit::Toast::new(
            format!("notice-{}", notice.id),
            crate::i18n::localize(notice.text.clone()),
        );
        if let Some(action) = &notice.action {
            let (word, target, restore) = match action {
                NoticeAction::RestoreArchived(id) => (undo.clone(), id.clone(), true),
                NoticeAction::RunCron(id) => (
                    shared_word("gui.job.run_once", "Run it now"),
                    id.clone(),
                    false,
                ),
            };
            let notice_id = notice.id;
            toast = toast.action(
                &kit,
                word.as_str(),
                false,
                move |s: &mut State, _tx: &mut rune::Tx| {
                    s.notices.retain(|notice| notice.id != notice_id);
                    if restore {
                        s.unarchive_session(&target);
                    } else {
                        s.run_cron_id(&target);
                    }
                },
            );
        }
        let toast = toast.build(&kit);
        let toast = if motion_allowed() {
            let spring = Easing::cubic(0.2, 0.9, 0.3, 1.3);
            let enter = Transition::scale(0.96)
                .combined(Transition::offset(0.0, 12.0))
                .combined(Transition::opacity());
            toast
                .transition(Transition::asymmetric(enter, Transition::none()))
                .transition_motion(Curve::tween(0.27, spring), Anim::INSTANT)
                .transition_opacity_motion(Curve::tween(0.27, spring), Anim::INSTANT)
        } else {
            toast.transition(Transition::none())
        };
        region = region.toast(toast);
    }
    layer.push(region.build(&kit));
    layer
}

/// The menu of a row that declares actions: the words it holds, and the
/// conversation another one can start from an answer, the way the React
/// transcript offers them on a right-click.
fn ctx_menu_layer(state: &State, light: bool) -> Vec<El> {
    let mut layer = Vec::new();
    let Some(id) = state.ctx_menu else {
        return layer;
    };
    let Some((x, y)) = state.ctx_menu_point else {
        return layer;
    };
    let Some(entry) = state.entries.iter().find(|entry| entry.id == id) else {
        return layer;
    };
    let (text, name, can_branch) = match entry.role {
        Role::Raven => (entry.text.clone(), "Answer", true),
        Role::Notice => (notice_copy_text(entry), "Notice", false),
        _ => return layer,
    };
    let kit = raven_kit(light);
    let copy = rune_kit::MenuItem::new(crate::i18n::localize("Copy".into()))
        .key("ctx-menu-copy")
        .icon(&icons::COPY)
        .on_select_tx(move |s: &mut State, tx: &mut rune::Tx| {
            let text = text.clone();
            tx.copy_then(
                text,
                move |s: &mut State, res: Result<(), rune::CopyError>, tx: &mut rune::Tx| {
                    if res.is_ok() {
                        s.copied = Some(id);
                        s.copied_at = Some(s.clock_s);
                        tx.wake_after_key(
                            rune::WakeKey::new(1),
                            std::time::Duration::from_millis(2100),
                        );
                    }
                },
            );
            s.close_ctx_menu();
        });
    let mut menu = rune_kit::Menu::new("ctx-menu")
        .label(crate::i18n::localize(name.into()))
        .item(copy)
        .open(true)
        .at(x, y)
        .on_close(|s: &mut State| s.close_ctx_menu());
    if can_branch && state.selected.is_some() && !state.reads_imported() {
        menu = menu.item(
            rune_kit::MenuItem::new(crate::i18n::localize("Branch".into()))
                .key("ctx-menu-branch")
                .icon(&icons::BRANCH)
                .on_select(|s: &mut State| {
                    s.close_ctx_menu();
                    s.branch_session();
                }),
        );
    }
    menu.build_overlay(&kit, &mut layer);
    layer
}

/// The words a notice offers to copy: its line and the detail under it.
fn notice_copy_text(entry: &Entry) -> String {
    let detail = entry
        .notice
        .as_ref()
        .map(|notice| notice.detail.as_str())
        .unwrap_or_default();
    if detail.trim().is_empty() {
        entry.text.clone()
    } else {
        dotted(&entry.text, &detail)
    }
}

/// One settings section: the tab it opens, the row key, the label and the mark.
struct SettingsSection {
    tab: SettingsTab,
    key: &'static str,
    label_key: &'static str,
    label_fallback: &'static str,
    desc_key: &'static str,
    desc_fallback: &'static str,
    group: usize,
    icon: &'static Icon,
}

const SETTINGS_GROUPS: [(&str, &str); 3] = [
    ("gui.settings.nav.preferences", "Preferences and usage"),
    ("gui.settings.nav.capabilities", "Models and capabilities"),
    ("gui.settings.nav.maintenance", "Maintenance and info"),
];

const SETTINGS_SECTIONS: [SettingsSection; 7] = [
    SettingsSection {
        tab: SettingsTab::General,
        key: "settings-nav-general",
        label_key: "gui.settings.nav.general",
        label_fallback: "General",
        desc_key: "gui.settings.nav.general_desc",
        desc_fallback: "Choose the interface language and appearance.",
        group: 0,
        icon: &icons::SETTINGS,
    },
    SettingsSection {
        tab: SettingsTab::Usage,
        key: "settings-nav-usage",
        label_key: "gui.settings.nav.usage",
        label_fallback: "Usage",
        desc_key: "gui.settings.nav.usage_desc",
        desc_fallback: "Review model requests, token usage, and estimated costs.",
        group: 0,
        icon: &icons::USAGE,
    },
    SettingsSection {
        tab: SettingsTab::Providers,
        key: "settings-nav-providers",
        label_key: "gui.settings.nav.provider",
        label_fallback: "Model providers",
        desc_key: "gui.settings.nav.provider_desc",
        desc_fallback: "Connect providers and manage their endpoints and models.",
        group: 1,
        icon: &icons::CUBE,
    },
    SettingsSection {
        tab: SettingsTab::Model,
        key: "settings-nav-models",
        label_key: "gui.settings.nav.model",
        label_fallback: "Model settings",
        desc_key: "gui.settings.nav.model_desc",
        desc_fallback: "Assign models to conversations, memory, and media tools.",
        group: 1,
        icon: &icons::MODEL_SETTINGS,
    },
    SettingsSection {
        tab: SettingsTab::Cron,
        key: "settings-nav-cron",
        label_key: "gui.settings.nav.cron",
        label_fallback: "Schedules",
        desc_key: "gui.settings.nav.cron_desc",
        desc_fallback: "Create and manage scheduled tasks.",
        group: 1,
        icon: &icons::CLOCK,
    },
    SettingsSection {
        tab: SettingsTab::Archive,
        key: "settings-nav-archive",
        label_key: "gui.settings.nav.archive",
        label_fallback: "Archive",
        desc_key: "gui.settings.nav.archive_desc",
        desc_fallback: "Review archived conversations and manage automatic archiving.",
        group: 2,
        icon: &icons::ARCHIVE,
    },
    SettingsSection {
        tab: SettingsTab::About,
        key: "settings-nav-about",
        label_key: "gui.settings.nav.about",
        label_fallback: "About",
        desc_key: "gui.settings.nav.about_desc",
        desc_fallback: "View the Raven version, updates, and project information.",
        group: 2,
        icon: &icons::INFO,
    },
];

fn settings_section(tab: SettingsTab) -> &'static SettingsSection {
    SETTINGS_SECTIONS
        .iter()
        .find(|section| section.tab == tab)
        .unwrap_or(&SETTINGS_SECTIONS[0])
}

fn settings_nav_row(state: &State, section: &SettingsSection, stacked: bool) -> El {
    let active = state.settings_tab == section.tab;
    let title = shared_word(section.label_key, section.label_fallback);
    let mut control = row()
        .key(section.key)
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .w_full()
        .min_h(if stacked { 44.0 } else { 34.0 })
        .px(10.0)
        .gap(9.0)
        .center_y()
        .radius(8.0)
        .fill(if active {
            color(SETTINGS_NAV_ON)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(glyph(
            section.icon,
            16.0,
            if active { GOLD } else { SETTINGS_NAV_ICO },
        ))
        .child(
            label(
                title.as_str(),
                14.0,
                if active { 600.0 } else { 450.0 },
                if active { TEXT } else { MUTED },
            )
            .grow(1.0)
            .truncate(),
        );
    if stacked {
        control = control.py(4.0);
        if !active {
            control = control.border_sides([1.0; 4], color(SET_RULE_SOFT));
        }
    } else {
        control = control.h(34.0);
    }
    if active {
        control = control
            .current(rune::Current::True)
            .border_sides([0.0, 0.0, 0.0, 3.0], color(SET_ACCENT));
    }
    let tab = section.tab;
    control.on_press(move |s: &mut State| s.show_settings_tab(tab))
}

fn settings_nav_group(
    state: &State,
    group: usize,
    sections: &[SettingsSection],
    stacked: bool,
) -> Option<El> {
    let needle = settings_needle(state);
    let (group_key, group_fallback) = SETTINGS_GROUPS[group];
    let group_title = shared_word(group_key, group_fallback);
    let shown: Vec<&SettingsSection> = sections
        .iter()
        .filter(|section| section.group == group)
        .filter(|section| settings_matches(section, &group_title, &needle))
        .collect();
    if shown.is_empty() {
        return None;
    }
    if stacked {
        let tracks = [
            rune::GridTrack::new(0.0, 1.0),
            rune::GridTrack::new(0.0, 1.0),
        ];
        let mut grid = el()
            .key(format!("settings-nav-group-{group}"))
            .w_full()
            .gaps(4.0, 4.0)
            .grid_columns(&tracks)
            .child(
                group_label(group_title.as_str())
                    .px(10.0)
                    .py(4.0)
                    .grid_place(0, 2, 0, 1),
            );
        for (index, section) in shown.iter().enumerate() {
            grid = grid.child(settings_nav_row(state, section, true).grid_place(
                index % 2,
                1,
                1 + index / 2,
                1,
            ));
        }
        return Some(grid);
    }
    Some(
        col()
            .key(format!("settings-nav-group-{group}"))
            .w_full()
            .gap(2.0)
            .child(group_label(group_title.as_str()).px(10.0).py(4.0))
            .children(
                shown
                    .iter()
                    .map(|section| settings_nav_row(state, section, false)),
            ),
    )
}

/// The words the reader is looking for, in the shape the names are read in.
fn settings_needle(state: &State) -> String {
    state.settings_query.text.trim().to_lowercase()
}

/// Whether a section is one of the ones the reader is looking for: its name,
/// its description or the group it sits in, in either language.
fn settings_matches(section: &SettingsSection, group: &str, needle: &str) -> bool {
    if needle.is_empty() {
        return true;
    }
    let label = shared_word(section.label_key, section.label_fallback).to_lowercase();
    let desc = shared_word(section.desc_key, section.desc_fallback).to_lowercase();
    let group = group.to_lowercase();
    let group_local = crate::i18n::localize(group.clone()).to_lowercase();
    let words = [
        label,
        section.label_fallback.to_lowercase(),
        desc,
        section.desc_fallback.to_lowercase(),
        group.clone(),
        group_local,
    ];
    words.iter().any(|word| word.contains(needle))
}

/// The box the reader types in to narrow the settings list.
fn settings_search(state: &State) -> El {
    let hint = shared_word("gui.settings.nav.search", "Find a setting");
    let field = text_input(&state.settings_query, TextStyle::new(13.0, 450.0).lh(18.0))
        .key("settings-search")
        .label(hint.clone())
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .color(color(TEXT))
        .placeholder(hint, color(FAINT))
        .on_edit(|s: &mut State| &mut s.settings_query);
    row()
        .key("settings-nav-search")
        .w_full()
        .h(32.0)
        .px(9.0)
        .gap(7.0)
        .center_y()
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .focus_within_ring(2.0, -1.0, color(SET_ACCENT))
        .child(glyph(&icons::SEARCH, 14.0, FAINT))
        .child(field)
}

fn settings_nav_toggle(state: &State) -> El {
    let sections = shared_word("gui.settings.nav.sections", "Settings sections");
    let section = settings_section(state.settings_tab);
    let current = shared_word(section.label_key, section.label_fallback);
    let open = state.settings_nav_open;
    let label_text = format!("{sections} {current}");
    row()
        .key("settings-nav-toggle")
        .role("button")
        .label(label_text)
        .expanded(open)
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .w_full()
        .min_h(44.0)
        .px(11.0)
        .py(7.0)
        .gap(8.0)
        .center_y()
        .radius(CTL_R)
        .fill(color(SET_PAPER_2))
        .border_sides([1.0; 4], color(SET_RULE))
        .child(plain(sections, 14.0, 450.0, SET_INK).shrink())
        .child(
            row()
                .grow(1.0)
                .min_w(0.0)
                .justify_end()
                .child(plain(current, 14.0, 450.0, SET_MUTED).truncate()),
        )
        .child(glyph(&icons::CHEVRON_DOWN, 16.0, SET_INK).rotate(if open {
            std::f32::consts::PI
        } else {
            0.0
        }))
        .on_press(State::toggle_settings_nav)
}

fn settings_nav(state: &State, stacked: bool, height: f32) -> El {
    let mut nav = col().key("settings-nav").min_h(0.0).fill(color(SET_RAIL));
    if stacked {
        nav = nav
            .w_full()
            .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE));
        let mut list = col()
            .key("settings-nav-list")
            .w_full()
            .min_h(0.0)
            .pl(16.0)
            .pr(16.0)
            .pt(12.0)
            .pb(12.0)
            .gap(0.0)
            .scroll(ScrollSpec::default())
            .child(settings_nav_toggle(state));
        if state.settings_nav_open {
            list = list.max_h((height * 0.54).min(288.0));
            let mut items = col()
                .key("settings-nav-items")
                .w_full()
                .gap(10.0)
                .mt(8.0)
                .child(settings_search(state));
            let mut groups = 0;
            for group in 0..SETTINGS_GROUPS.len() {
                if let Some(block) = settings_nav_group(state, group, &SETTINGS_SECTIONS, true) {
                    items = items.child(block);
                    groups += 1;
                }
            }
            if groups == 0 {
                items = items.child(
                    label(
                        shared_word("gui.settings.nav.no_matches", "No matching sections"),
                        13.0,
                        450.0,
                        MUTED,
                    )
                    .key("settings-nav-empty")
                    .px(10.0)
                    .py(4.0)
                    .w_full()
                    .wrap_anywhere(),
                );
            }
            list = list.child(items);
        }
        return nav.child(list.scroll_bar_styled(overlay_bar()));
    }
    nav = nav
        .w(236.0)
        .h_full()
        .border_sides([0.0, 1.0, 0.0, 0.0], color(SET_RULE))
        .child(row().h(58.0).px(18.0).center_y().child(label(
            shared_word("gui.page.set", "Settings").as_str(),
            16.0,
            600.0,
            SET_INK,
        )));
    let mut items = col()
        .key("settings-nav-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .pl(12.0)
        .pr(8.0)
        .pb(16.0)
        .gap(10.0)
        .scroll(ScrollSpec::default())
        .child(settings_search(state));
    let mut groups = 0;
    for group in 0..SETTINGS_GROUPS.len() {
        if let Some(block) = settings_nav_group(state, group, &SETTINGS_SECTIONS, false) {
            items = items.child(block);
            groups += 1;
        }
    }
    if groups == 0 {
        items = items.child(
            label(
                shared_word("gui.settings.nav.no_matches", "No matching sections"),
                13.0,
                450.0,
                MUTED,
            )
            .key("settings-nav-empty")
            .px(10.0)
            .py(4.0)
            .w_full()
            .wrap_anywhere(),
        );
    }
    nav.child(items.scroll_bar_styled(overlay_bar()))
}

fn settings_content(state: &State, width: f32) -> El {
    let panel = match state.settings_tab {
        SettingsTab::General => general_page(state),
        SettingsTab::Usage => usage_page(state),
        SettingsTab::Cron => cron_page(state),
        SettingsTab::Archive => archive_page(state),
        SettingsTab::Model => settings(state),
        SettingsTab::Providers => providers_page(state, width),
        SettingsTab::About => about_page(state),
    };
    panel_entrance(panel)
}

fn settings_modal(state: &State, layout: Layout) -> El {
    let stacked = layout.width <= SETTINGS_COMPACT;
    let width = if stacked {
        layout.width * 0.96
    } else {
        1240.0_f32.min(layout.width * 0.92)
    };
    let height = if stacked {
        layout.visible_height() * 0.92
    } else {
        820.0_f32.min(layout.visible_height() * 0.90)
    };
    let section = settings_section(state.settings_tab);
    let title = if stacked {
        shared_word("gui.page.set", "Settings")
    } else {
        shared_word(section.label_key, section.label_fallback)
    };
    let close_size = if stacked { 44.0 } else { 34.0 };
    let desc = shared_word(section.desc_key, section.desc_fallback);
    let close_title = shared_word("gui.close", "Close");
    let close = row()
        .key("settings-close")
        .role("button")
        .label(close_title.as_str())
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .size(close_size, close_size)
        .center()
        .radius(8.0)
        .hover_fill(color(WASH))
        .help(close_title)
        .child(glyph(&icons::CLOSE, 16.0, SET_INK_2))
        .on_press(State::close_settings);
    let header = row()
        .key("settings-header")
        .w_full()
        .center_y()
        .gap(12.0)
        .px(if stacked { 16.0 } else { 24.0 })
        .pt(if stacked { 10.0 } else { 15.0 })
        .pb(if stacked { 10.0 } else { 13.0 })
        .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE_SOFT))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(3.0)
                .child(label(title.as_str(), 20.0, 600.0, SET_INK).truncate())
                .child(label(desc.as_str(), 12.5, 400.0, SET_MUTED).wrap_anywhere()),
        )
        .child(close);
    let body = col()
        .key("settings-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .child(settings_content(state, layout.width))
        .scroll_bar_styled(overlay_bar());
    let nav = settings_nav(state, stacked, layout.visible_height());
    let mut card = if stacked {
        col().child(header).child(nav).child(body)
    } else {
        let main = col()
            .key("settings-main")
            .grow(1.0)
            .min_w(0.0)
            .min_h(0.0)
            .child(header)
            .child(body);
        row().child(nav).child(main)
    };
    let (center, radii, tint, stop) = if light_mode() {
        (
            [0.0, 0.0],
            [width * 1.2, height * 0.45],
            Color::srgb_u8(224, 166, 58).alpha(0.1),
            0.62,
        )
    } else {
        (
            [0.88, -0.06],
            [width * 0.55, height * 0.42],
            Color::srgb_u8(233, 180, 76).alpha(0.16),
            0.70,
        )
    };
    let lamp = el()
        .key("settings-lamp")
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .a11y_hidden()
        .radial_gradient(center, radii, [(0.0, tint), (stop, tint.alpha(0.0))]);
    card = card
        .key("settings-shell")
        .role("dialog")
        .label(shared_word("gui.page.set", "Settings"))
        .modal(true, State::close_settings)
        .on_escape(|s: &mut State, tx: &mut rune::Tx| {
            if !s.text_composing() {
                s.escape(tx);
            }
        })
        .w(width)
        .h(height)
        .radius(MODAL_R)
        .clip_rounded(MODAL_R)
        .fill(color(SET_PAPER))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(SET_RULE))
        .child(lamp);
    if motion_allowed() {
        card = card
            .transition(Transition::scale(0.94).combined(Transition::offset(0.0, 8.0)))
            .transition_motion(
                Curve::tween(0.18, Easing::cubic(0.18, 1.32, 0.32, 1.0)),
                Curve::tween(0.15, Easing::EASE_IN),
            )
            .transition_opacity_motion(
                Curve::tween(0.17, Easing::EASE),
                Curve::tween(0.15, Easing::EASE_IN),
            );
    } else {
        card = card.transition(Transition::none());
    }
    card = settings_focus_ring(card);
    el().key("settings-veil")
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .fill(Color::BLACK.alpha(0.4))
        .backdrop_blur(3.0)
        .center()
        .child(card)
}

/// The settings dialog runs on its own warm token set: the web dialog
/// re-points `--focus-warm` at `--set-accent`, so every keyboard ring inside
/// it draws in the accent rather than the page's focus gold.
fn settings_focus_ring(mut node: El) -> El {
    if !node.children.is_empty() {
        let children = std::mem::take(&mut node.children);
        node.children = children.into_iter().map(settings_focus_ring).collect();
    }
    let Some(cold) = node.cold.get() else {
        return node;
    };
    let Some(focus) = cold.focus.get() else {
        return node;
    };
    if let Some(ring) = &focus.ring {
        if ring.color == color(FOCUS_WARM)
            && let Some(ring) = node.cold_mut().focus.ring.as_mut()
        {
            ring.color = color(SET_ACCENT);
        }
        return node;
    }
    let draws_default = focus.enabled
        && !focus.disabled
        && !focus.opt_out
        && !focus.ring_off
        && !focus.within
        && focus.ring_for.is_none()
        && focus.highlight.is_none()
        && cold.input.is_none();
    if draws_default {
        node = node.focus_ring(1.0, -1.0, color(SET_ACCENT));
    }
    node
}

#[cfg(test)]
mod settings_search_tests {
    use super::{SETTINGS_SECTIONS, settings_matches, settings_needle};
    use crate::app::State;
    use rune::TextEdit;

    #[test]
    fn a_setting_is_found_by_the_words_the_reader_types() {
        assert!(settings_matches(
            &SETTINGS_SECTIONS[1],
            "Preferences and usage",
            "usage"
        ));
        assert!(!settings_matches(
            &SETTINGS_SECTIONS[1],
            "Preferences and usage",
            "cron"
        ));
    }

    #[test]
    fn a_group_is_found_by_its_own_name() {
        assert!(settings_matches(
            &SETTINGS_SECTIONS[2],
            "Models and capabilities",
            "capabilit"
        ));
        assert!(!settings_matches(
            &SETTINGS_SECTIONS[2],
            "Models and capabilities",
            "preference"
        ));
    }

    #[test]
    fn a_setting_is_found_by_its_description() {
        assert!(settings_matches(
            &SETTINGS_SECTIONS[4],
            "Models and capabilities",
            "scheduled"
        ));
    }

    #[test]
    fn an_empty_search_leaves_every_setting_in_the_list() {
        assert!(settings_matches(
            &SETTINGS_SECTIONS[0],
            "Preferences and usage",
            ""
        ));
    }

    #[test]
    fn the_words_are_read_as_they_were_typed() {
        let mut state = State::default();
        assert_eq!(settings_needle(&state), "");
        state.settings_query = TextEdit::new("  Cron ");
        assert_eq!(settings_needle(&state), "cron");
    }

    #[test]
    fn settings_rings_follow_the_control_and_the_pill_owns_its_keyboard_outline() {
        use super::*;
        fn find<'a>(el: &'a El, key: &str) -> Option<&'a El> {
            if el.key_ref() == Some(key) {
                return Some(el);
            }
            el.children.iter().find_map(|child| find(child, key))
        }
        let mut state = State::default();
        state.demo();
        state.role_pill_focus = Some("title".into());
        let tree = settings_focus_ring(
            col()
                .child(settings_nav_toggle(&state))
                .child(general_page(&state))
                .child(role_row(&state, "title"))
                .child(providers_page(&state, 920.0))
                .child(cron_chip("choice", "Daily", true, |_| {})),
        );
        let focus = |key: &str| {
            find(&tree, key)
                .unwrap_or_else(|| panic!("missing {key}"))
                .cold
                .get()
                .unwrap()
                .focus
                .get()
                .unwrap()
        };
        for (key, offset) in [
            ("settings-nav-toggle", -2.0),
            ("language-en", -2.0),
            ("theme-dark", -2.0),
            ("motion-toggle", -1.0),
            ("choice", -1.0),
            ("provider-filter-toggle", -1.0),
            ("role-pill-wrap-title", -1.0),
            ("role-clear-title", -4.0),
        ] {
            let ring = focus(key).ring.unwrap();
            assert_eq!(
                (ring.width, ring.offset, ring.color),
                (2.0, offset, color(SET_ACCENT)),
                "{key}"
            );
        }
        assert!(focus("role-pill-wrap-title").within_keyboard);
        assert!(focus("role-pill-title").ring_off);
    }

    #[test]
    fn settings_controls_focus_in_the_accent() {
        use super::{FOCUS_WARM, LIGHT, SET_ACCENT, color, settings_focus_ring, theme::Tone};
        use rune::{col, row};
        use std::sync::atomic::Ordering;
        for light in [true, false] {
            LIGHT.store(light, Ordering::Relaxed);
            let accent = Tone::resolve(SET_ACCENT, light);
            let control = row().key("control").focusable(true);
            let explicit =
                row()
                    .key("explicit")
                    .focusable(true)
                    .focus_ring(2.0, -2.0, color(FOCUS_WARM));
            let silent = row().key("silent").focusable(true).no_focus_ring();
            let tree = settings_focus_ring(col().child(control).child(explicit).child(silent));
            let ring = |node: &rune::El| {
                node.cold
                    .get()
                    .and_then(|cold| cold.focus.get())
                    .and_then(|focus| focus.ring)
            };
            for (i, width) in [1.0, 2.0].into_iter().enumerate() {
                let ring = ring(&tree.children[i]).unwrap();
                assert_eq!(
                    (ring.width, ring.offset, ring.color),
                    (width, -width, accent)
                );
            }
            assert!(ring(&tree.children[2]).is_none());
        }
    }
}

fn theme_preview_window(light: bool) -> El {
    row()
        .grow(1.0)
        .min_w(0.0)
        .shrink()
        .h_full()
        .radius(5.0)
        .fill(BASE.resolve(light))
        .child(
            col()
                .w(26.0)
                .min_w(0.0)
                .shrink()
                .h_full()
                .padding(4.0)
                .gap(3.0)
                .fill(PANEL.resolve(light))
                .child(el().w_full().h(3.0).radius(1.5).fill(RULE.resolve(light)))
                .child(
                    el().w_full()
                        .max_w(12.0)
                        .h(3.0)
                        .radius(1.5)
                        .fill(FAINT.resolve(light)),
                ),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .h_full()
                .padding(5.0)
                .gap(4.0)
                .child(
                    el().w_full()
                        .max_w(22.0)
                        .h(3.0)
                        .radius(1.5)
                        .fill(FAINT.resolve(light)),
                )
                .child(el().w_full().h(16.0).radius(3.0).fill(PANEL.resolve(light))),
        )
}

fn theme_preview(theme: Theme) -> El {
    let light = || theme_preview_window(true);
    let dark = || theme_preview_window(false);
    let mut shot = row().w_full().h(76.0).gap(2.0).clip_rounded(5.0);
    shot = match theme {
        Theme::Light => shot.child(light()),
        Theme::Dark => shot.child(dark()),
        Theme::System => shot.child(light()).child(dark()),
    };
    shot
}

fn theme_card(
    state: &State,
    theme: Theme,
    name: &str,
    key: &str,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let selected = state.theme == theme;
    col()
        .key(key)
        .role("radio")
        .label(name)
        .checked(selected)
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .grow(1.0)
        .min_w(0.0)
        .padding(12.0)
        .gap(12.0)
        .radius(12.0)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .press_scale(0.98)
        .child(theme_preview(theme))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .px(2.0)
                .child(label(name, 13.0, 500.0, TEXT).grow(1.0).truncate())
                .child(el().size(14.0, 14.0).radius(7.0).border_sides(
                    [if selected { 4.0 } else { 1.5 }; 4],
                    color(if selected { GOLD } else { RULE }),
                )),
        )
        .on_press(action)
}

fn general_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-general-page")
        .w_full()
        .px(20.0)
        .pt(18.0)
        .pb(26.0)
        .gap(26.0);
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let language_title = shared_word("gui.settings.general.language", "Language");
    let language_sub = shared_word(
        "gui.settings.general.language_sub",
        "Choose the language the interface uses.",
    );
    let zh_label = shared_word("gui.settings.general.lang_zh", "Chinese");
    let en_label = shared_word("gui.settings.general.lang_en", "English");
    let language = row()
        .key("settings-general-language")
        .w_full()
        .center_y()
        .gap(20.0)
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(3.0)
                .child(label(language_title.as_str(), 14.0, 500.0, TEXT))
                .child(label(language_sub.as_str(), 13.0, 400.0, SET_FAINT).wrap_anywhere()),
        )
        .child(segmented_control(
            "language-seg",
            vec![
                segmented_item(
                    "language-zh",
                    zh_label.as_str(),
                    state.language == "zh",
                    None,
                    |s: &mut State| {
                        if !s.general_busy {
                            s.set_language("zh");
                        }
                    },
                ),
                segmented_item(
                    "language-en",
                    en_label.as_str(),
                    state.language == "en",
                    None,
                    |s: &mut State| {
                        if !s.general_busy {
                            s.set_language("en");
                        }
                    },
                ),
            ],
        ));
    let theme_title = shared_word("gui.settings.general.theme", "Appearance");
    let theme_sub = shared_word(
        "gui.settings.general.theme_sub",
        "Choose a theme or match your system settings.",
    );
    let theme_system = shared_word("gui.settings.general.theme_system", "System");
    let theme_light = shared_word("gui.settings.general.theme_light", "Light");
    let theme_dark = shared_word("gui.settings.general.theme_dark", "Dark");
    let theme = col()
        .key("settings-general-theme")
        .w_full()
        .gap(12.0)
        .child(
            col()
                .gap(3.0)
                .child(label(theme_title.as_str(), 14.0, 500.0, TEXT))
                .child(label(theme_sub.as_str(), 13.0, 400.0, SET_FAINT).wrap_anywhere()),
        )
        .child(
            row()
                .w_full()
                .gap(12.0)
                .role("radiogroup")
                .label(theme_title.as_str())
                .child(theme_card(
                    state,
                    Theme::System,
                    theme_system.as_str(),
                    "theme-system",
                    State::use_system,
                ))
                .child(theme_card(
                    state,
                    Theme::Light,
                    theme_light.as_str(),
                    "theme-light",
                    State::use_light,
                ))
                .child(theme_card(
                    state,
                    Theme::Dark,
                    theme_dark.as_str(),
                    "theme-dark",
                    State::use_dark,
                )),
        );
    panel = panel
        .child(language)
        .child(el().w_full().h(1.0).fill(color(RULE)))
        .child(theme)
        .child(el().w_full().h(1.0).fill(color(RULE)))
        .child(
            col()
                .key("general-avatar")
                .w_full()
                .gap(8.0)
                .child(label(
                    shared_word("gui.settings.general.avatar", "Agent avatar style"),
                    14.0,
                    600.0,
                    TEXT,
                ))
                .child(label(
                    shared_word(
                        "gui.settings.general.avatar_sub",
                        "Choose how Raven and its team appear in new conversations, running tasks and the Agent Hub.",
                    ),
                    12.0,
                    450.0,
                    SET_MUTED,
                ).w_full().wrap_anywhere())
                .child(
                    row()
                        .gap(8.0)
                        .pt(4.0)
                        .child(
                            button(
                                "avatar-material",
                                &shared_word("gui.settings.general.avatar_material", "Material"),
                                state.avatar_style == AvatarStyle::Material,
                                true,
                                |s| s.set_avatar_style(AvatarStyle::Material),
                            )
                            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
                            .checked(state.avatar_style == AvatarStyle::Material),
                        )
                        .child(
                            button(
                                "avatar-flat",
                                &shared_word("gui.settings.general.avatar_flat", "Flat"),
                                state.avatar_style == AvatarStyle::Flat,
                                true,
                                |s| s.set_avatar_style(AvatarStyle::Flat),
                            )
                            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
                            .checked(state.avatar_style == AvatarStyle::Flat),
                        ),
                ),
        )
        .child(el().w_full().h(1.0).fill(color(RULE)))
        .child(
            row()
                .key("general-motion")
                .w_full()
                .center_y()
                .justify_between()
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(3.0)
                        .child(label(shared_word("gui.set.motion", "Reduce motion"), 14.0, 600.0, SET_INK))
                        .child(label(
                            shared_word(
                                "gui.set.motion_hint",
                                "Turns off every transition and animation except the streaming cursor.",
                            ),
                            12.0,
                            450.0,
                            SET_MUTED,
                        ).wrap_anywhere()),
                )
                .child(
                    row()
                        .key("motion-toggle")
                        .role("switch")
                        .label(shared_word("gui.set.motion", "Reduce motion"))
                        .checked(state.reduce_motion)
                        .focusable(true)
                        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
                        .cursor(rune::Cursor::Pointer)
                        .size(40.0, 24.0)
                        .padding(3.0)
                        .radius(12.0)
                        .fill(color(if state.reduce_motion { GOLD } else { RULE }))
                        .on_press(|s: &mut State| s.set_reduce_motion(!s.reduce_motion))
                        .child(
                            el()
                                .key("motion-switch-thumb")
                                .offset(if state.reduce_motion { 16.0 } else { 0.0 }, 0.0)
                                .offset_motion(Anim::INSTANT)
                                .size(18.0, 18.0)
                                .radius(9.0)
                                .fill(color(BASE)),
                        ),
                ),
        );
    panel
}

fn usage_fmt(value: u64) -> String {
    if value >= 1_000_000 {
        format!("{:.1}M", value as f64 / 1_000_000.0)
    } else if value >= 1_000 {
        format!("{}k", (value as f64 / 1_000.0).round() as u64)
    } else {
        value.to_string()
    }
}

fn usage_money(value: Option<f64>) -> String {
    format!("${:.2}", value.unwrap_or(0.0))
}

fn usage_hit(input: Option<u64>, cached: Option<u64>) -> f64 {
    let cached = cached.unwrap_or(0);
    let all = input.unwrap_or(0) + cached;
    if all == 0 {
        0.0
    } else {
        cached as f64 / all as f64
    }
}

fn usage_card(key: &str, title: Option<String>, body: El) -> El {
    let mut card = col()
        .key(key)
        .w_full()
        .radius(10.0)
        .fill(color(SET_PAPER_2))
        .border_sides([1.0; 4], color(SET_RULE))
        .clip_rounded(10.0);
    if let Some(title) = title {
        card = card.child(
            row()
                .w_full()
                .px(15.0)
                .pt(12.0)
                .pb(10.0)
                .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE_SOFT))
                .child(
                    text(title)
                        .font(TextStyle::new(14.0, 600.0).lh(20.0))
                        .color(color(SET_INK)),
                ),
        );
    }
    card.child(body)
}

fn usage_quiet_empty(key: &str, icon: &'static Icon, message: String) -> El {
    col()
        .key(key)
        .w_full()
        .px(24.0)
        .py(34.0)
        .center()
        .gap(8.0)
        .child(glyph(icon, 18.0, SET_FAINT))
        .child(
            text(message)
                .font(TextStyle::new(13.0, 400.0).lh(20.8))
                .color(color(SET_FAINT))
                .wrap_anywhere()
                .center(),
        )
}

fn usage_empty_state(
    key: &str,
    icon: &'static Icon,
    title: String,
    sub: String,
    action: Option<(&str, String, fn(&mut State))>,
) -> El {
    let mut col = col()
        .key(key)
        .w_full()
        .px(24.0)
        .pt(34.0)
        .pb(38.0)
        .center()
        .gap(0.0)
        .child(
            col()
                .size(44.0, 44.0)
                .center()
                .radius(12.0)
                .fill(color(SET_RAIL_2))
                .box_shadow(rune::Shadow {
                    inset: true,
                    ..shadow(0.0, 0.0, 1.0, color(SET_RULE_SOFT))
                })
                .child(glyph(icon, 20.0, SET_FAINT))
                .mb(14.0),
        )
        .child(
            text(title)
                .font(TextStyle::new(14.0, 600.0).lh(20.0))
                .color(color(SET_INK))
                .center(),
        )
        .child(
            text(sub)
                .font(TextStyle::new(13.0, 400.0).lh(20.8))
                .color(color(SET_MUTED))
                .mt(5.0)
                .wrap_anywhere()
                .center(),
        );
    if let Some((button_key, label, action)) = action {
        col = col.child(
            row()
                .key(button_key)
                .role("button")
                .label(label.clone())
                .focusable(true)
                .h(32.0)
                .px(13.0)
                .min_w(if crate::i18n::is_chinese() {
                    64.0
                } else {
                    88.0
                })
                .center()
                .mt(16.0)
                .radius(8.0)
                .fill(color(GO))
                .border_sides([1.0; 4], color(GO))
                .hover_brightness(1.18)
                .press_scale(0.97)
                .child(
                    text(label)
                        .font(TextStyle::new(13.0, 500.0).lh(18.0))
                        .color(color(GO_INK)),
                )
                .on_press(action),
        );
    }
    col
}

fn usage_seg_button(
    key: String,
    title: String,
    selected: bool,
    right_border: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let mut button = row()
        .key(key)
        .role("button")
        .label(title.clone())
        .checked(selected)
        .focusable(enabled)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .disabled(!enabled)
        .h(26.0)
        .px(12.0)
        .center()
        .radius(5.0)
        .fill(if selected {
            color(SET_PAPER_2)
        } else {
            Color::TRANSPARENT
        })
        .border_sides(
            [0.0, if right_border { 1.0 } else { 0.0 }, 0.0, 0.0],
            color(SET_RULE),
        )
        .child(
            text(title)
                .font(TextStyle::new(14.0, if selected { 500.0 } else { 400.0 }).lh(20.0))
                .color(color(if selected { SET_INK } else { SET_MUTED })),
        );
    if selected {
        button = button.box_shadow(shadow(1.0, 2.0, 0.0, Color::srgb_u8(0, 0, 0).alpha(0.06)));
    }
    button.on_press(action)
}

fn usage_tile(label: &str, value: &str, good: bool) -> El {
    col()
        .grow(1.0)
        .min_w(112.0)
        .px(14.0)
        .py(12.0)
        .fill(color(SET_PAPER_2))
        .child(
            text(value)
                .font(TextStyle::new(21.0, 600.0).lh(25.2))
                .color(color(if good { SET_ACCENT } else { SET_INK })),
        )
        .child(
            text(label.to_owned())
                .font(TextStyle::new(12.0, 400.0).lh(16.0))
                .color(color(SET_FAINT))
                .mt(2.0),
        )
}

fn usage_head_cell(label: String, width: f32) -> El {
    row().w(width).justify_end().center_y().px(7.0).child(
        text(label)
            .font(TextStyle::new(11.0, 600.0).lh(15.0))
            .color(color(SET_FAINT))
            .truncate(),
    )
}

fn usage_num_cell(value: String, width: f32) -> El {
    row().w(width).justify_end().center_y().px(7.0).child(
        text(value)
            .font(TextStyle::new(13.0, 400.0).lh(18.0))
            .color(color(SET_INK)),
    )
}

fn usage_models_table(usage: &crate::protocol::SettingsUsage, priced: bool) -> El {
    let any_write = usage
        .llm
        .models
        .iter()
        .any(|model| model.cache_write_tokens.unwrap_or(0) > 0);
    let most = usage
        .llm
        .models
        .iter()
        .map(|model| model.calls)
        .max()
        .unwrap_or(0)
        .max(1);
    let header_key = |key: &str, fallback: &str| shared_word(key, fallback).to_uppercase();
    let numeric = 62.0_f32;
    let hit_width = 46.0_f32;
    let cost_width = 68.0_f32;
    let mut header = row()
        .w_full()
        .px(5.0)
        .pt(8.0)
        .pb(8.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE))
        .child(
            el().grow(1.0).min_w(0.0).px(7.0).child(
                text(header_key("gui.settings.usage.model", "Model"))
                    .font(TextStyle::new(11.0, 600.0).lh(15.0))
                    .color(color(SET_FAINT)),
            ),
        )
        .child(usage_head_cell(
            header_key("gui.settings.usage.calls", "Calls"),
            numeric,
        ))
        .child(usage_head_cell(
            header_key("gui.settings.usage.input_fresh", "Uncached input"),
            numeric,
        ))
        .child(usage_head_cell(
            header_key("gui.settings.usage.input_cached", "Cached input"),
            numeric,
        ));
    if any_write {
        header = header.child(usage_head_cell(
            header_key("gui.settings.usage.cache_write", "Cache write"),
            numeric,
        ));
    }
    header = header
        .child(usage_head_cell(
            header_key("gui.settings.usage.output", "Output"),
            numeric,
        ))
        .child(usage_head_cell(
            header_key("gui.settings.usage.hit", "Cache hit"),
            hit_width,
        ));
    if priced {
        header = header.child(usage_head_cell(
            header_key("gui.settings.usage.cost", "Estimated cost"),
            cost_width,
        ));
    }
    let mut body = col()
        .key("usage-models-table")
        .w_full()
        .gap(0.0)
        .child(header);
    let total = usage.llm.models.len();
    for (index, model) in usage.llm.models.iter().enumerate() {
        let share = (model.calls as f32 / most as f32).clamp(0.0, 1.0);
        let mut line = row()
            .w_full()
            .px(5.0)
            .py(8.0)
            .center_y()
            .border_sides(
                [0.0, 0.0, if index + 1 < total { 1.0 } else { 0.0 }, 0.0],
                color(SET_RULE_SOFT),
            )
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(4.0)
                    .px(7.0)
                    .child(
                        text(model.model.clone())
                            .font(TextStyle::new(12.0, 400.0).mono().lh(18.0))
                            .color(color(SET_INK))
                            .wrap_anywhere(),
                    )
                    .child(
                        el().w_full().h(3.0).radius(2.0).child(
                            el().w_frac(share)
                                .h(3.0)
                                .radius(2.0)
                                .fill(color(SET_ACCENT_2)),
                        ),
                    ),
            )
            .child(usage_num_cell(model.calls.to_string(), numeric))
            .child(usage_num_cell(
                usage_fmt(model.input_tokens.unwrap_or(0)),
                numeric,
            ))
            .child(usage_num_cell(
                usage_fmt(model.cache_read_tokens.unwrap_or(0)),
                numeric,
            ));
        if any_write {
            line = line.child(usage_num_cell(
                match model.cache_write_tokens {
                    Some(value) if value > 0 => usage_fmt(value),
                    _ => "\u{2014}".into(),
                },
                numeric,
            ));
        }
        line = line
            .child(usage_num_cell(
                usage_fmt(model.output_tokens.unwrap_or(0)),
                numeric,
            ))
            .child(usage_num_cell(
                format!(
                    "{}%",
                    (usage_hit(model.input_tokens, model.cache_read_tokens) * 100.0).round() as i64
                ),
                hit_width,
            ));
        if priced {
            line =
                line.child(
                    row().w(cost_width).justify_end().center_y().px(7.0).child(
                        match model.cost_usd {
                            Some(cost) => text(usage_money(Some(cost)))
                                .font(TextStyle::new(13.0, 400.0).lh(18.0))
                                .color(color(SET_INK)),
                            None => shared_plain(
                                "gui.settings.usage.no_price",
                                "No price",
                                13.0,
                                400.0,
                                SET_FAINT,
                            ),
                        },
                    ),
                );
        }
        body = body.child(line);
    }
    body
}

fn usage_tools_table(usage: &crate::protocol::SettingsUsage) -> El {
    let total = usage.tools.counts.len();
    let mut body = col().key("usage-tools-table").w_full().gap(0.0);
    body = body.child(
        row()
            .w_full()
            .px(12.0)
            .pt(8.0)
            .pb(8.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE))
            .child(
                text(shared_word("gui.settings.usage.tool", "Tool").to_uppercase())
                    .font(TextStyle::new(11.0, 600.0).lh(15.0))
                    .color(color(SET_FAINT))
                    .grow(1.0),
            )
            .child(
                text(shared_word("gui.settings.usage.count", "Count").to_uppercase())
                    .font(TextStyle::new(11.0, 600.0).lh(15.0))
                    .color(color(SET_FAINT)),
            ),
    );
    for (index, tool) in usage.tools.counts.iter().enumerate() {
        body = body.child(
            row()
                .w_full()
                .px(12.0)
                .py(8.0)
                .center_y()
                .border_sides(
                    [0.0, 0.0, if index + 1 < total { 1.0 } else { 0.0 }, 0.0],
                    color(SET_RULE_SOFT),
                )
                .child(
                    text(tool.name.clone())
                        .font(TextStyle::new(13.0, 400.0).lh(18.0))
                        .color(color(SET_INK))
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(
                    text(tool.count.to_string())
                        .font(TextStyle::new(13.0, 400.0).lh(18.0))
                        .color(color(SET_INK)),
                ),
        );
    }
    body
}

fn usage_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-usage-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .pt(18.0)
        .pl(20.0)
        .pr(20.0)
        .pb(26.0)
        .gap(16.0);
    let ranges = ["1", "7", "30", "90", "custom"];
    let selected_kind = if state.usage_custom {
        "custom"
    } else {
        match state.usage_days {
            1 => "1",
            7 => "7",
            30 => "30",
            90 => "90",
            _ => "",
        }
    };
    let mut seg = row()
        .h(32.0)
        .padding(2.0)
        .gap(2.0)
        .radius(8.0)
        .border_sides([1.0; 4], color(SET_RULE))
        .fill(color(SET_RAIL_2))
        .clip_rounded(8.0);
    for (index, kind) in ranges.into_iter().enumerate() {
        let title = match kind {
            "1" => shared_word("gui.settings.usage.today", "Today"),
            "custom" => shared_word("gui.settings.usage.custom", "Custom"),
            days => {
                let fallback = format!("{days} days");
                shared_fill("gui.settings.usage.days", &fallback, &[("n", days)])
            }
        };
        let key = if kind == "custom" {
            "usage-custom".to_owned()
        } else {
            format!("usage-{kind}")
        };
        let selected = selected_kind == kind;
        let action: Box<dyn Fn(&mut State)> = if kind == "custom" {
            Box::new(State::select_usage_custom)
        } else {
            let days = kind.parse::<u64>().unwrap_or(30);
            Box::new(move |s: &mut State| s.set_usage_days(days))
        };
        seg = seg.child(usage_seg_button(
            key,
            title,
            selected,
            index + 1 < ranges.len(),
            !state.usage_busy,
            move |s: &mut State| action(s),
        ));
    }
    let range_row = row()
        .w_full()
        .px(15.0)
        .py(11.0)
        .center_y()
        .gap(14.0)
        .child(
            text(shared_word("gui.settings.usage.range", "Range"))
                .font(TextStyle::new(14.0, 400.0).lh(20.0))
                .color(color(SET_INK))
                .grow(1.0),
        )
        .child(seg);
    let mut range_body = col().w_full().gap(0.0).child(range_row);
    if state.usage_custom {
        let from_label = shared_word("gui.settings.usage.from", "From");
        let to_label = shared_word("gui.settings.usage.to", "To");
        let from_input = text_input(
            &state.usage_from,
            TextStyle::new(14.0, 450.0).mono().lh(20.0),
        )
        .key("usage-from")
        .label(from_label.clone())
        .w(140.0)
        .h(32.0)
        .px(9.0)
        .radius(CTL_R)
        .fill(color(SET_PAPER))
        .border_sides([1.0; 4], color(SET_CONTROL))
        .color(color(SET_INK))
        .placeholder("YYYY-MM-DD".to_owned(), color(SET_MUTED))
        .on_edit(|s: &mut State| &mut s.usage_from)
        .on_submit(|s: &mut State, _| s.apply_usage_range())
        .on_focus_lost(|s: &mut State, _| s.apply_usage_range());
        let to_input = text_input(&state.usage_to, TextStyle::new(14.0, 450.0).mono().lh(20.0))
            .key("usage-to")
            .label(to_label.clone())
            .w(140.0)
            .h(32.0)
            .px(9.0)
            .radius(CTL_R)
            .fill(color(SET_PAPER))
            .border_sides([1.0; 4], color(SET_CONTROL))
            .color(color(SET_INK))
            .placeholder("YYYY-MM-DD".to_owned(), color(SET_MUTED))
            .on_edit(|s: &mut State| &mut s.usage_to)
            .on_submit(|s: &mut State, _| s.apply_usage_range())
            .on_focus_lost(|s: &mut State, _| s.apply_usage_range());
        let mut custom = row()
            .key("usage-custom-range")
            .w_full()
            .px(15.0)
            .py(10.0)
            .center_y()
            .gap(8.0)
            .fill(color(SET_RAIL_2))
            .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE_SOFT))
            .child(
                text(from_label)
                    .font(TextStyle::new(13.0, 400.0).lh(18.0))
                    .color(color(SET_MUTED)),
            )
            .child(field_shell(from_input).grow(0.0).min_w(140.0))
            .child(
                text(to_label)
                    .font(TextStyle::new(13.0, 400.0).lh(18.0))
                    .color(color(SET_MUTED)),
            )
            .child(field_shell(to_input).grow(0.0).min_w(140.0));
        if let Some(usage) = &state.usage {
            custom = custom.child(
                text(shared_fill(
                    "gui.settings.usage.n_days",
                    "{n} days",
                    &[("n", &usage.days.to_string())],
                ))
                .font(TextStyle::new(13.0, 400.0).mono().lh(18.0))
                .color(color(SET_MUTED)),
            );
        }
        range_body = range_body.child(custom);
    }
    panel = panel.child(usage_card("usage-range-card", None, range_body));
    let Some(usage) = &state.usage else {
        let card = if state.usage_busy {
            usage_card(
                "usage-loading-card",
                None,
                row().w_full().px(15.0).py(24.0).center().child(
                    text(crate::i18n::localize("Loading usage...".into()))
                        .font(TextStyle::new(13.0, 400.0).lh(18.0))
                        .color(color(SET_FAINT)),
                ),
            )
        } else {
            let retry = shared_word("gui.plug.retry", "Retry");
            usage_card(
                "usage-unavailable-card",
                None,
                usage_empty_state(
                    "usage-unavailable",
                    &icons::ALERT_CIRCLE,
                    shared_word(
                        "gui.settings.usage.unavailable",
                        "Can't reach the Raven service",
                    ),
                    shared_word(
                        "gui.settings.usage.unavailable_sub",
                        "Retry once it is back up.",
                    ),
                    Some(("usage-retry", retry, State::retry_usage)),
                ),
            )
        };
        let mut out = panel.child(card);
        if let Some(error) = &state.error {
            out = out.child(
                row()
                    .key("usage-error")
                    .role("alert")
                    .px(15.0)
                    .pb(9.0)
                    .child(label(error, 13.0, 400.0, CLAY).wrap_anywhere()),
            );
        }
        return out;
    };
    let total = &usage.llm.total;
    let priced = total.calls > total.cost_missing_calls;
    if total.calls == 0 && usage.tools.counts.is_empty() {
        let mut out = panel.child(usage_card(
            "usage-empty-card",
            None,
            usage_empty_state(
                "usage-empty",
                &icons::USAGE,
                shared_word("gui.settings.usage.empty_t", "No usage yet"),
                shared_word(
                    "gui.settings.usage.empty_sub",
                    "Nothing was used in this range. Try a longer one.",
                ),
                None,
            ),
        ));
        if let Some(error) = &state.error {
            out = out.child(
                row()
                    .key("usage-error")
                    .role("alert")
                    .px(15.0)
                    .pb(9.0)
                    .child(label(error, 13.0, 400.0, CLAY).wrap_anywhere()),
            );
        }
        return out;
    }
    let mut tiles = row().w_full().flex_wrap().gap(1.0).fill(color(SET_RULE));
    tiles = tiles.child(usage_tile(
        &shared_word("gui.settings.usage.calls", "Calls"),
        &format_token_count(total.calls),
        false,
    ));
    if priced {
        tiles = tiles.child(usage_tile(
            &shared_word("gui.settings.usage.cost", "Estimated cost"),
            &usage_money(total.cost_usd),
            false,
        ));
    }
    tiles = tiles
        .child(usage_tile(
            &shared_word("gui.settings.usage.output", "Output"),
            &usage_fmt(total.output_tokens.unwrap_or(0)),
            false,
        ))
        .child(usage_tile(
            &shared_word("gui.settings.usage.hit", "Cache hit"),
            &format!(
                "{:.1}%",
                usage_hit(total.input_tokens, total.cache_read_tokens) * 100.0
            ),
            true,
        ));
    panel = panel.child(usage_card("usage-tiles", None, tiles));
    if priced {
        let max = usage
            .daily
            .iter()
            .filter_map(|day| day.cost_usd)
            .fold(0.01_f64, f64::max);
        let mut bars = row()
            .key("usage-bars")
            .w_full()
            .h(96.0)
            .pt(14.0)
            .pl(15.0)
            .pr(15.0)
            .gap(3.0)
            .items_end();
        for day in &usage.daily {
            let value = day.cost_usd.unwrap_or(0.0).max(0.0);
            let height = (value / max * 82.0).round().max(2.0) as f32;
            let ink = if value > 0.0 { GOLD } else { RULE };
            bars = bars.child(
                el().key(format!("usage-bcol-{}", day.date))
                    .grow(1.0)
                    .min_w(0.0)
                    .h_full()
                    .justify_end()
                    .radius(8.0)
                    .hover_fill(color(SET_ACCENT_WASH))
                    .child(
                        el().key(format!("usage-bar-{}", day.date))
                            .w_full()
                            .h(height)
                            .radius(2.0)
                            .fill(color(ink))
                            .opacity(if value > 0.0 { 0.85 } else { 1.0 })
                            .help(dotted(&day.date, &usage_money(Some(value)))),
                    ),
            );
        }
        let body = col().w_full().gap(0.0).child(bars).child(
            row()
                .w_full()
                .justify_between()
                .px(15.0)
                .pt(6.0)
                .pb(12.0)
                .child(
                    text(usage.from.clone())
                        .font(TextStyle::new(11.0, 400.0).lh(15.0))
                        .color(color(SET_FAINT)),
                )
                .child(
                    text(usage.to.clone())
                        .font(TextStyle::new(11.0, 400.0).lh(15.0))
                        .color(color(SET_FAINT)),
                ),
        );
        panel = panel.child(usage_card(
            "usage-bars-card",
            Some(shared_word("gui.settings.usage.cost", "Estimated cost")),
            body,
        ));
    }
    let models_body = if usage.llm.models.is_empty() {
        usage_quiet_empty(
            "usage-models-empty",
            &icons::USAGE,
            shared_word("gui.settings.usage.none", "Nothing in this range"),
        )
    } else {
        usage_models_table(usage, priced)
    };
    panel = panel.child(usage_card(
        "usage-models-card",
        Some(shared_word("gui.settings.usage.by_model", "By model")),
        models_body,
    ));
    let tools_body = if usage.tools.counts.is_empty() {
        usage_quiet_empty(
            "usage-tools-empty",
            &icons::USAGE,
            shared_word("gui.settings.usage.none", "Nothing in this range"),
        )
    } else {
        usage_tools_table(usage)
    };
    panel = panel.child(usage_card(
        "usage-tools-card",
        Some(shared_word("gui.settings.usage.by_tool", "By tool")),
        tools_body,
    ));
    if let Some(error) = &state.error {
        panel = panel.child(
            row()
                .key("usage-error")
                .role("alert")
                .px(15.0)
                .pb(9.0)
                .child(label(error, 13.0, 400.0, CLAY).wrap_anywhere()),
        );
    }
    panel
}

fn schedule_label(job: &CronJob) -> String {
    let words = crate::cron::schedule_words(job);
    if job.kind == "cron" && !job.tz.is_empty() {
        in_parens(&words, &job.tz)
    } else {
        words
    }
}

/// One choice the editor offers, as a chip the reader picks.
fn cron_chip(key: &str, text: &str, selected: bool, action: impl Fn(&mut State) + 'static) -> El {
    let text = crate::i18n::localize(text.to_owned());
    row()
        .key(key)
        .role("button")
        .label(text.clone())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .h(28.0)
        .px(9.0)
        .center()
        .radius(14.0)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .child(label(
            text.as_str(),
            11.5,
            600.0,
            if selected { TEXT } else { MUTED },
        ))
        .on_press(action)
}

/// The list: the search, the button that adds one, and the jobs in two runs
/// -- the ones that are on, then the ones that are not.
fn cron_side(state: &State, jobs: &[CronJob]) -> El {
    let term = state.cron_search.text.trim().to_lowercase();
    let mut on: Vec<&CronJob> = Vec::new();
    let mut off: Vec<&CronJob> = Vec::new();
    for job in jobs {
        if !term.is_empty()
            && !job.name.to_lowercase().contains(&term)
            && !job.message.to_lowercase().contains(&term)
        {
            continue;
        }
        if job.enabled {
            on.push(job);
        } else {
            off.push(job);
        }
    }
    let search_word = shared_word("gui.cron.search", "Search schedules\u{2026}");
    let add_word = shared_word("gui.cron_new", "New schedule");
    let search = text_input(&state.cron_search, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("cron-search")
        .label(search_word.as_str())
        .single_line()
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(search_word.as_str(), color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_search);
    let add = row()
        .key("cron-new")
        .role("button")
        .label(add_word.as_str())
        .focusable(true)
        .h(32.0)
        .px(11.0)
        .gap(6.0)
        .center()
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH))
        .child(glyph(&icons::PLUS, 12.0, TEXT))
        .child(label(add_word.as_str(), 12.5, 600.0, TEXT))
        .on_press(|s: &mut State| s.open_cron_new());
    let mut rows = col()
        .key("cron-rows")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(3.0);
    if on.is_empty() && off.is_empty() && !jobs.is_empty() {
        rows = rows.child(
            label(
                shared_word("gui.cron.f_none", "No schedule matches.").as_str(),
                12.0,
                450.0,
                MUTED,
            )
            .key("cron-empty"),
        );
    }
    if !on.is_empty() {
        rows = rows.child(
            label(
                shared_word("gui.cron.g_on", "On").as_str(),
                11.0,
                600.0,
                MUTED,
            )
            .key("cron-group-on"),
        );
        rows = rows.children(on.iter().copied().map(|job| cron_row(state, job)));
    }
    if !off.is_empty() {
        rows = rows.child(
            label(
                shared_word("gui.cron.g_off", "Off").as_str(),
                11.0,
                600.0,
                MUTED,
            )
            .key("cron-group-off"),
        );
        rows = rows.children(off.iter().copied().map(|job| cron_row(state, job)));
    }
    col()
        .key("cron-list")
        .w(260.0)
        .h_full()
        .gap(8.0)
        .child(search)
        .child(add)
        .child(rows)
}

fn cron_row(state: &State, job: &CronJob) -> El {
    let selected = state.cron_selected.as_deref() == Some(job.id.as_str());
    let id = job.id.clone();
    let broke = job.last_status.as_deref() == Some("error");
    let sub = if broke && let Some(at) = job.last_run_at_ms {
        let failed = shared_word("gui.cron.failed", "Failed");
        format!(
            "{failed} \u{b7} {}",
            crate::clock::instant_label(at, &crate::clock::now())
        )
    } else {
        schedule_label(job)
    };
    let switch_id = job.id.clone();
    let mut item = row()
        .key(format!("cron-{}", job.id))
        .role("button")
        .label(job.name.as_str())
        .focusable(true)
        .h(46.0)
        .center_y()
        .gap(8.0)
        .px(9.0)
        .w_full()
        .radius(CTL_R)
        .fill(if selected {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            el().size(6.0, 6.0)
                .radius(3.0)
                .fill(color(if job.enabled { GREEN } else { RULE })),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(
                    label(
                        job.name.as_str(),
                        13.0,
                        if selected { 600.0 } else { 450.0 },
                        if selected { TEXT } else { MUTED },
                    )
                    .truncate(),
                )
                .child(
                    label(sub.as_str(), 11.0, 450.0, if broke { ERROR } else { MUTED }).truncate(),
                ),
        )
        .child(switch_control(
            &format!("cron-switch-{}", job.id),
            job.enabled,
            shared_fill(
                "gui.caps.toggle_aria",
                "{name} toggle",
                &[("name", &job.name)],
            )
            .as_str(),
            !state.cron_busy,
            move |s: &mut State| s.toggle_cron_id(&switch_id),
        ));
    item = item.on_press(move |s: &mut State| s.select_cron(&id));
    item
}

/// The editor: the name, the frequency, and what the job says when it fires.
fn cron_form(state: &State, edit: &CronEdit) -> El {
    let field = |key: &'static str, title: &str, input: El| {
        col()
            .key(key)
            .gap(3.0)
            .child(label(title, 11.0, 500.0, MUTED))
            .child(input)
    };
    let name_word = shared_word("gui.job.name", "Name");
    let name_ph = shared_word("gui.job.name_ph", "Give this schedule a name");
    let what_word = shared_word("gui.job.what", "Instruction");
    let what_ph = shared_word(
        "gui.job.what_ph",
        "What to send Raven when it fires - write it the way you would say it",
    );
    let name = text_input(&state.cron_name, TextStyle::new(12.5, 450.0))
        .key("cron-name")
        .label(name_word.as_str())
        .single_line()
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(name_ph.as_str(), color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_name)
        .on_submit(|s: &mut State, _| s.save_cron());
    let message = text_input(&state.cron_message, TextStyle::new(12.5, 450.0).lh(18.0))
        .key("cron-message")
        .label(what_word.as_str())
        .w_full()
        .h(72.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(what_ph.as_str(), color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_message);
    let clock = text_input(&state.cron_at, TextStyle::new(12.5, 450.0))
        .key("cron-at")
        .label(crate::i18n::tr("Time"))
        .single_line()
        .w(120.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("09:00", color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_at);
    let dom = text_input(&state.cron_dom, TextStyle::new(12.5, 450.0))
        .key("cron-dom")
        .label(crate::i18n::tr("Day of month"))
        .single_line()
        .w(90.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("1", color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_dom);
    let instant = text_input(&state.cron_at_local, TextStyle::new(12.5, 450.0))
        .key("cron-at-local")
        .label(shared_word("gui.freq.once", "Once").as_str())
        .single_line()
        .w(200.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("2026-12-24T09:30", color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_at_local);
    let expr = text_input(&state.cron_expr, TextStyle::new(12.5, 450.0))
        .key("cron-expr")
        .label(shared_word("gui.cron.expr_lab", "Expression").as_str())
        .single_line()
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("0 8 * * *", color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_expr);
    let hours: Vec<(String, u64)> = vec![
        (shared_word("gui.freq.hour", "Hourly"), 3_600_000),
        (
            shared_fill("gui.cron.h.every_h", "every {n} h", &[("n", "2")]),
            7_200_000,
        ),
        (
            shared_fill("gui.cron.h.every_h", "every {n} h", &[("n", "3")]),
            10_800_000,
        ),
        (
            shared_fill("gui.cron.h.every_h", "every {n} h", &[("n", "4")]),
            14_400_000,
        ),
        (
            shared_fill("gui.cron.h.every_h", "every {n} h", &[("n", "6")]),
            21_600_000,
        ),
        (
            shared_fill("gui.cron.h.every_h", "every {n} h", &[("n", "12")]),
            43_200_000,
        ),
    ];
    let mut hourly = row().key("cron-hours").w_full().gap(6.0);
    let mut hourly_more = row().key("cron-hours-more").w_full().gap(6.0);
    for (index, (text, every_ms)) in hours.iter().enumerate() {
        let key = format!("cron-freq-hour-{}", index + 1);
        let ms = *every_ms;
        let chip = cron_chip(
            &key,
            text.as_str(),
            edit.freq == Freq::Hour && edit.every_ms == ms,
            move |s: &mut State| s.set_cron_every(ms),
        );
        if index < 3 {
            hourly = hourly.child(chip);
        } else {
            hourly_more = hourly_more.child(chip);
        }
    }
    let mut freq = row().key("cron-freqs").w_full().gap(6.0);
    freq = freq
        .child(cron_chip(
            "cron-freq-day",
            shared_word("gui.freq.day", "Daily").as_str(),
            edit.freq == Freq::Day,
            |s: &mut State| s.set_cron_freq(Freq::Day),
        ))
        .child(cron_chip(
            "cron-freq-week",
            shared_word("gui.freq.week", "Weekly").as_str(),
            edit.freq == Freq::Week,
            |s: &mut State| s.set_cron_freq(Freq::Week),
        ))
        .child(cron_chip(
            "cron-freq-month",
            shared_word("gui.freq.month", "Monthly").as_str(),
            edit.freq == Freq::Month,
            |s: &mut State| s.set_cron_freq(Freq::Month),
        ))
        .child(cron_chip(
            "cron-freq-once",
            shared_word("gui.freq.once", "Once").as_str(),
            edit.freq == Freq::Once,
            |s: &mut State| s.set_cron_freq(Freq::Once),
        ))
        .child(cron_chip(
            "cron-freq-cron",
            shared_word("gui.freq.cron", "Custom").as_str(),
            edit.freq == Freq::Cron,
            |s: &mut State| s.set_cron_freq(Freq::Cron),
        ));
    let mut controls = col().key("cron-controls").w_full().gap(8.0);
    match edit.freq {
        Freq::Hour => {}
        Freq::Day => controls = controls.child(field("cron-field-time", "Time", clock)),
        Freq::Week => {
            let mut days = row().key("cron-weekdays").w_full().gap(6.0);
            for index in 0..7 {
                let wd = index as u32;
                let key = format!("cron-dow-{index}");
                let dow_key = format!("gui.cron.h.dow{index}");
                let fallback = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][index];
                let name = shared_word(&dow_key, fallback);
                days = days.child(cron_chip(
                    &key,
                    name.as_str(),
                    edit.wd == wd,
                    move |s: &mut State| s.set_cron_weekday(wd),
                ));
            }
            controls = controls
                .child(field("cron-field-weekday", "Weekday", days))
                .child(field("cron-field-time", "Time", clock));
        }
        Freq::Month => {
            controls = controls
                .child(field("cron-field-dom", "Day of month", dom))
                .child(field("cron-field-time", "Time", clock));
        }
        Freq::Once => controls = controls.child(field("cron-field-once", "Once", instant)),
        Freq::Cron => {
            let echo = label(
                crate::cron::expr_human(state.cron_expr.text.as_str()),
                12.0,
                450.0,
                MUTED,
            )
            .key("cron-expr-echo");
            controls = controls
                .child(field("cron-field-expr", "Expression", expr))
                .child(echo);
        }
    }
    let freq_word = shared_word("gui.job.freq", "Frequency");
    col()
        .key("cron-form")
        .w_full()
        .gap(10.0)
        .child(field("cron-field-name", name_word.as_str(), name))
        .child(field(
            "cron-field-frequency",
            freq_word.as_str(),
            col().gap(6.0).child(hourly).child(hourly_more).child(freq),
        ))
        .child(controls)
        .child(field("cron-field-instruction", what_word.as_str(), message))
}

/// What the job has done, as far as the gateway remembers.
fn cron_runs(state: &State, job: &CronJob) -> El {
    let mut section = col().key("cron-runs").w_full().gap(6.0);
    let runs_title = shared_word("gui.cron.tab_runs", "Recent runs");
    let mut header = row()
        .gap(6.0)
        .center_y()
        .child(label(runs_title.as_str(), 12.0, 600.0, MUTED).key("cron-runs-title"));
    if state.cron_runs_id.as_deref() == Some(job.id.as_str()) && state.cron_runs.len() > 5 {
        let count = shared_fill(
            "gui.cron.runs_n",
            "{n} in all",
            &[("n", &state.cron_runs.len().to_string())],
        );
        header = header.child(label(count.as_str(), 11.0, 450.0, MUTED).key("cron-runs-count"));
    }
    section = section.child(header);
    if state.cron_runs_id.as_deref() != Some(job.id.as_str()) {
        let word = if state.cron_runs_busy {
            shared_word("gui.cron.reading", "Reading...")
        } else {
            shared_word("gui.cron.hist_none", "Never run.")
        };
        section = section.child(label(word.as_str(), 12.0, 450.0, MUTED).key("cron-runs-empty"));
        return section;
    }
    if state.cron_runs.is_empty() {
        section = section.child(
            label(
                shared_word("gui.cron.hist_none", "Never run.").as_str(),
                12.0,
                450.0,
                MUTED,
            )
            .key("cron-runs-empty"),
        );
        return section;
    }
    for (index, run) in state.cron_runs.iter().enumerate() {
        let at = crate::cron::instant_words(run.at_ms);
        let note = if run.preview.is_empty() {
            if run.ok {
                shared_word("gui.cron.ok", "Done")
            } else {
                shared_word("gui.cron.failed", "Failed")
            }
        } else {
            run.preview.clone()
        };
        section = section.child(
            row()
                .key(format!("cron-history-{index}"))
                .w_full()
                .gap(8.0)
                .child(el().size(6.0, 6.0).radius(3.0).fill(color(if run.ok {
                    GREEN
                } else {
                    ERROR
                })))
                .child(label(at.as_str(), 12.0, 500.0, MUTED))
                .child(
                    label(
                        note.as_str(),
                        12.0,
                        450.0,
                        if run.ok { TEXT } else { ERROR },
                    )
                    .grow(1.0)
                    .min_w(0.0),
                ),
        );
    }
    section
}

/// The job itself: what it says, what it is set to, and what it has done.
fn cron_editor(state: &State, edit: &CronEdit, job: Option<&CronJob>) -> El {
    let creating = job.is_none();
    let mut panel = col()
        .key("cron-detail")
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .gap(10.0);
    let title = match job {
        Some(job) => job.name.clone(),
        None => shared_word("gui.cron_new", "New schedule"),
    };
    panel = panel.child(label(title.as_str(), 18.0, 620.0, TEXT).key("cron-detail-name"));
    if job.is_none() {
        let hm = state.cron_at.text.trim().to_owned();
        let hm = if hm.is_empty() {
            "09:00".to_owned()
        } else {
            hm
        };
        let meta = match edit.freq {
            Freq::Once => {
                let raw = state.cron_at_local.text.trim();
                if raw.is_empty() {
                    shared_word("gui.cron.no_time", "No time picked yet")
                } else {
                    raw.replace('T', " ")
                }
            }
            Freq::Cron => crate::cron::expr_human(state.cron_expr.text.as_str()),
            Freq::Week => {
                let dow_key = format!("gui.cron.h.dow{}", edit.wd.min(6));
                let dow = shared_word(&dow_key, "Mon");
                format!("{dow} {hm}")
            }
            Freq::Month => {
                let dom_text = state.cron_dom.text.trim();
                let dom = if dom_text.is_empty() { "1" } else { dom_text };
                shared_fill(
                    "gui.cron.h.monthly",
                    "Day {d} of each month, {hm}",
                    &[("d", dom), ("hm", &hm)],
                )
            }
            Freq::Day => format!("{} {hm}", shared_word("gui.cron.h.daily", "Every day")),
            Freq::Hour => {
                let hours = (edit.every_ms / 3_600_000).max(1);
                if hours == 1 {
                    shared_word("gui.freq.hour", "Hourly")
                } else {
                    shared_fill(
                        "gui.cron.h.every_h",
                        "every {n} h",
                        &[("n", &hours.to_string())],
                    )
                }
            }
        };
        panel = panel.child(label(meta.as_str(), 12.5, 500.0, MUTED).key("cron-detail-draft"));
    }
    if let Some(job) = job {
        panel = panel.child(
            label(schedule_label(job).as_str(), 13.0, 500.0, MUTED).key("cron-detail-schedule"),
        );
        let next_text = if job.enabled {
            job.next_run_at_ms
                .map(|next| {
                    shared_fill(
                        "gui.cron.next_only",
                        "next {next}",
                        &[(
                            "next",
                            &crate::clock::instant_label(next, &crate::clock::now()),
                        )],
                    )
                })
                .unwrap_or_default()
        } else {
            shared_word("gui.cron.paused", "Off")
        };
        if !next_text.is_empty() {
            panel =
                panel.child(label(next_text.as_str(), 12.0, 450.0, MUTED).key("cron-detail-next"));
        }
        if let Some(error) = &job.last_error {
            panel = panel.child(
                label(error.as_str(), 12.0, 450.0, ERROR)
                    .key("cron-detail-error")
                    .wrap_anywhere(),
            );
        }
    }
    panel = panel.child(cron_form(state, edit));
    if let Some(error) = &state.cron_error {
        panel = panel.child(
            label(error.as_str(), 12.5, 500.0, ERROR)
                .key("cron-error")
                .wrap_anywhere(),
        );
    }
    panel = panel.child(
        row()
            .key("cron-actions")
            .w_full()
            .gap(8.0)
            .child(button(
                if creating { "cron-create" } else { "cron-save" },
                if creating {
                    shared_word("gui.cron.create", "Create")
                } else {
                    shared_word("gui.cron.save", "Save changes")
                }
                .as_str(),
                true,
                !state.cron_busy,
                State::save_cron,
            ))
            .child(button(
                "cron-cancel",
                shared_word("gui.cancel", "Cancel").as_str(),
                false,
                true,
                State::close_cron_edit,
            )),
    );
    if let Some(job) = job {
        panel = panel.child(cron_runs(state, job));
        panel = panel.child(
            row()
                .key("cron-job-actions")
                .w_full()
                .gap(8.0)
                .child(button(
                    "cron-run",
                    if state.cron_running {
                        shared_word("gui.cron.running_now", "Running")
                    } else {
                        shared_word("gui.cron.run_now", "Run now")
                    }
                    .as_str(),
                    false,
                    !state.cron_busy,
                    State::run_cron,
                ))
                .child(button(
                    "cron-session",
                    shared_word("gui.cron.open_sess", "Open its session").as_str(),
                    false,
                    !state.cron_busy,
                    State::open_cron_session,
                ))
                .child(button(
                    "cron-toggle",
                    if job.enabled { "Disable" } else { "Enable" },
                    false,
                    !state.cron_busy,
                    State::toggle_cron,
                ))
                .child(button(
                    "cron-delete",
                    shared_word("gui.cron.delete", "Delete").as_str(),
                    false,
                    !state.cron_busy,
                    State::ask_delete_cron,
                )),
        );
    }
    if let Some(status) = &state.cron_status {
        panel = panel.child(
            label(&crate::i18n::localize(status.clone()), 12.5, 500.0, MUTED)
                .key("cron-status")
                .wrap_anywhere(),
        );
    }
    panel
}

fn cron_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-cron-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(20.0)
        .gap(14.0)
        .fill(color(PANEL));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let Some(jobs) = &state.cron else {
        if state.cron_busy {
            return panel.child(label(
                shared_word("gui.settings.loading", "Loading").as_str(),
                14.0,
                500.0,
                MUTED,
            ));
        }
        return panel;
    };
    if jobs.is_empty() && state.cron_edit.is_none() {
        return panel.child(
            col()
                .key("cron-none")
                .w_full()
                .grow(1.0)
                .center()
                .gap(6.0)
                .child(label(
                    shared_word("gui.cron.none_t", "No schedules yet").as_str(),
                    15.0,
                    600.0,
                    TEXT,
                ))
                .child(
                    label(
                        shared_word(
                            "gui.cron.none",
                            "Ask Raven in a session, say \"every morning at 8...\", and it sets one up for you.",
                        )
                        .as_str(),
                        12.5,
                        450.0,
                        MUTED,
                    )
                    .max_w(360.0)
                    .center(),
                ),
        );
    }
    let list = cron_side(state, jobs);
    let detail = match state.cron_edit.as_ref() {
        Some(edit) => {
            let job = edit
                .id
                .as_deref()
                .and_then(|id| jobs.iter().find(|job| job.id.as_str() == id));
            cron_editor(state, edit, job)
        }
        None => col().grow(1.0).center().child(label(
            shared_word("gui.cron.pick", "Pick a schedule on the left").as_str(),
            14.0,
            500.0,
            MUTED,
        )),
    };
    panel.child(
        row()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(18.0)
            .child(list)
            .child(el().w(1.0).h_full().fill(color(RULE)))
            .child(detail),
    )
}

fn archive_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-archive-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(20.0)
        .gap(14.0)
        .fill(color(PANEL));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let heading = shared_word("gui.settings.archive.title", "Archived sessions");
    panel = panel.child(label(heading.as_str(), 15.0, 600.0, MUTED));
    let now = crate::clock::now();
    let mut list = col()
        .key("archive-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(6.0);
    match &state.archive {
        None => {
            let loading = shared_word("gui.settings.loading", "Loading");
            let widths = [240.0_f32, 170.0, 280.0, 200.0];
            let mut wait = col()
                .key("archive-wait")
                .role("status")
                .label(loading)
                .w_full()
                .gap(6.0);
            for width in widths {
                wait = wait.child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(10.0)
                        .px(10.0)
                        .py(8.0)
                        .radius(8.0)
                        .fill(color(PANEL))
                        .border_sides([1.0; 4], color(RULE))
                        .child(el().w(width).h(11.0).radius(5.0).fill(color(RAISED)))
                        .child(el().grow(1.0).min_w(0.0))
                        .child(el().w(64.0).h(22.0).radius(6.0).fill(color(RAISED)))
                        .child(el().w(52.0).h(22.0).radius(6.0).fill(color(RAISED))),
                );
            }
            list = list.child(wait);
        }
        Some(sessions) if sessions.is_empty() => {
            let empty_title = shared_word("gui.settings.archive.empty", "No archived sessions yet");
            let empty_sub = shared_word(
                "gui.settings.archive.empty_sub",
                "Archived sessions are kept here, and any of them can be restored.",
            );
            list = list.child(
                col()
                    .key("archive-empty")
                    .w_full()
                    .grow(1.0)
                    .center()
                    .items_center()
                    .gap(8.0)
                    .py(28.0)
                    .child(glyph(&icons::ARCHIVE, 28.0, FAINT))
                    .child(label(empty_title.as_str(), 14.0, 600.0, TEXT))
                    .child(
                        label(empty_sub.as_str(), 12.5, 450.0, MUTED)
                            .max_w(360.0)
                            .wrap_anywhere(),
                    ),
            );
        }
        Some(sessions) => {
            let restore_label = shared_word("gui.settings.archive.restore", "Restore");
            let delete_label = shared_word("gui.settings.archive.delete", "Delete");
            for session in sessions {
                let id = session.id.clone();
                let restore = id.clone();
                let delete = id.clone();
                let when = crate::clock::when_label(session.updated_at, &now);
                let title = session.display_title().to_owned();
                list = list.child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(10.0)
                        .px(10.0)
                        .py(8.0)
                        .radius(8.0)
                        .fill(color(PANEL))
                        .border_sides([1.0; 4], color(RULE))
                        .child(
                            row()
                                .grow(1.0)
                                .min_w(0.0)
                                .center_y()
                                .gap(6.0)
                                .child(
                                    text(title)
                                        .font(TextStyle::new(13.0, 550.0).lh(19.0))
                                        .color(color(TEXT))
                                        .min_w(0.0)
                                        .truncate(),
                                )
                                .child(
                                    text(when)
                                        .font(TextStyle::new(11.0, 450.0).mono().lh(16.0))
                                        .color(color(FAINT)),
                                ),
                        )
                        .child(button(
                            &format!("archive-restore-{id}"),
                            restore_label.as_str(),
                            false,
                            !state.archive_busy,
                            move |s: &mut State| s.restore_session(&restore),
                        ))
                        .child(button(
                            &format!("archive-delete-{id}"),
                            delete_label.as_str(),
                            false,
                            !state.archive_busy,
                            move |s: &mut State| s.ask_delete_archive(&delete),
                        )),
                );
            }
        }
    }
    panel = panel.child(list.scroll_bar_styled(overlay_bar()));
    let auto_on = crate::app::auto_archive_on(&state.settings_raw);
    let auto_title = shared_word("gui.settings.archive.auto", "Auto-archive");
    let auto_sub = shared_fill(
        "gui.settings.archive.auto_sub",
        "Sessions with no new message for {n} days",
        &[("n", "30")],
    );
    panel = panel.child(
        row()
            .key("archive-auto-row")
            .w_full()
            .center_y()
            .justify_between()
            .gap(10.0)
            .padding(10.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(2.0)
                    .child(label(auto_title.as_str(), 13.0, 600.0, TEXT))
                    .child(label(auto_sub.as_str(), 11.5, 450.0, MUTED)),
            )
            .child(switch_control(
                "archive-auto-switch",
                auto_on,
                &auto_title,
                !state.archive_busy,
                move |s: &mut State| s.set_auto_archive(!auto_on),
            )),
    );
    if let Some(status) = &state.archive_status {
        panel = panel.child(label(status.as_str(), 12.5, 500.0, MUTED));
    }
    panel
}

fn channel_label(name: &str) -> String {
    match name {
        "feishu" => "Feishu",
        "wecom" => "WeCom",
        "weixin" => "WeChat",
        "slack" => "Slack",
        "dingtalk" => "DingTalk",
        "qq" => "QQ",
        "telegram" => "Telegram",
        "discord" => "Discord",
        "whatsapp" => "WhatsApp",
        "email" => "Email",
        "matrix" => "Matrix",
        "mochat" => "MoChat",
        other => other,
    }
    .into()
}

fn browser_url_label(url: &str) -> String {
    url.trim_start_matches("https://")
        .trim_start_matches("http://")
        .to_owned()
}

fn browser_tab_name(tab: &BrowserTab) -> String {
    if !tab.title.trim().is_empty() {
        return tab.title.clone();
    }
    let shown = browser_url_label(&tab.url);
    if shown.trim().is_empty() {
        shared_word("gui.br.tab_blank", "New tab")
    } else {
        shown
    }
}

fn browser_favicon(state: &State, tab: &BrowserTab) -> El {
    let origin = tab.web_origin().unwrap_or_default();
    if let Some((_, pixels)) = state.browser_favicons.iter().find(|(key, _)| key == origin) {
        return el()
            .key(format!("browser-favicon-{}", tab.index))
            .size(13.0, 13.0)
            .clip_rounded(3.0)
            .a11y_hidden()
            .pixels_fit(pixels, SurfaceFit::Fit);
    }
    let host = origin
        .split_once("://")
        .map(|(_, host)| host)
        .unwrap_or_default();
    let letter = host
        .chars()
        .next()
        .map(|ch| ch.to_ascii_uppercase().to_string())
        .unwrap_or_else(|| "\u{b7}".to_owned());
    col()
        .size(13.0, 13.0)
        .center()
        .radius(3.0)
        .fill(color(RAISED))
        .a11y_hidden()
        .child(
            text(letter)
                .font(TextStyle::new(8.5, 700.0).mono().lh(10.0))
                .color(color(MUTED)),
        )
}

fn browser_tab_chip(state: &State, tab: &BrowserTab) -> El {
    let index = tab.index;
    let active = tab.active;
    let loading = tab.loading == Some(true);
    let name = browser_tab_name(tab);
    let title = if tab.title.trim().is_empty() {
        tab.url.clone()
    } else {
        tab.title.clone()
    };
    let mut chip = row()
        .key(format!("browser-tab-{index}-activate"))
        .role("tab")
        .label(title.as_str())
        .help(title)
        .focusable(true)
        .press_on_return()
        .max_w(200.0)
        .min_w(0.0)
        .shrink()
        .h(29.0)
        .px(7.0)
        .pl(10.0)
        .gap(7.0)
        .center_y()
        .radius(8.0)
        .corners([8.0, 8.0, 0.0, 0.0])
        .hover_group()
        .hover_motion_within(hover_fade(), hover_fade());
    if active {
        chip = chip
            .fill(color(INK))
            .current(rune::Current::True)
            .border_sides([1.0, 1.0, 0.0, 1.0], color(FOCUS_WARM));
    } else {
        chip = chip.hover_fill(color(RAISED));
    }
    let mark = if loading {
        spinner(10.0, AMBER)
    } else {
        browser_favicon(state, tab)
    };
    chip = chip.child(mark).child(
        label(
            name.as_str(),
            11.5,
            450.0,
            if active { TEXT } else { MUTED },
        )
        .shrink()
        .min_w(0.0)
        .truncate(),
    );
    let mut close = row()
        .key(format!("browser-tab-{index}-close"))
        .role("button")
        .label(shared_word("gui.br.tab_close", "Close tab"))
        .focusable(true)
        .size(15.0, 15.0)
        .center()
        .radius(4.0)
        .hover_fill(color(LINE))
        .child(glyph(&icons::CLOSE, 9.0, FAINT));
    if !active {
        close = close
            .group_opacity(0.0, 1.0)
            .hover_motion_within(hover_fade(), hover_fade());
    }
    let close_index = index;
    close = close.on_press(move |s: &mut State| s.browser_close_tab(close_index));
    chip = chip.child(close);
    if !active {
        let activate_index = index;
        chip = chip.on_press(move |s: &mut State| s.browser_activate_tab(activate_index));
    }
    chip
}

fn browser_tab_strip(state: &State, tabs: &[BrowserTab]) -> El {
    let mut row_tabs = row().items_end().gap(3.0).px(6.0).pt(6.0);
    for tab in tabs {
        row_tabs = row_tabs.child(browser_tab_chip(state, tab));
    }
    let add_title = shared_word("gui.br.tab_new", "New tab");
    row_tabs = row_tabs.child(
        row()
            .key("browser-new-tab")
            .role("button")
            .label(add_title.as_str())
            .help(add_title)
            .focusable(true)
            .self_center()
            .size(24.0, 24.0)
            .center()
            .radius(6.0)
            .hover_fill(color(RAISED))
            .child(glyph(&icons::PLUS, 14.0, MUTED))
            .on_press(|s: &mut State| s.browser_new_tab()),
    );
    row()
        .key("browser-tabs")
        .w_full()
        .items_end()
        .fill(color(PANEL))
        .child(row_tabs.scroll_x().grow(1.0).min_w(0.0))
}

fn browser_icon_button(
    key: &str,
    icon: &'static Icon,
    title: &str,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let control = row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .help(title)
        .focusable(enabled)
        .disabled(!enabled)
        .size(28.0, 28.0)
        .center()
        .radius(8.0)
        .hover_fill(color(HOVER))
        .press_scale(0.96)
        .child(glyph(icon, 15.0, if enabled { MUTED } else { FAINT }));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn browser_security_icon(url: &str) -> El {
    let lower = url.to_ascii_lowercase();
    if lower.starts_with("https:") {
        glyph(&icons::LOCK, 12.0, GREEN)
    } else if lower.starts_with("http:") {
        glyph(&icons::INSECURE, 12.0, GOLD)
    } else {
        glyph(&icons::SEARCH, 12.0, FAINT)
    }
}

fn browser_bar(state: &State, strip: bool, loading: bool) -> El {
    let started = state
        .browser
        .as_ref()
        .and_then(|browser| browser.started)
        .unwrap_or(false);
    let can_back = state
        .browser
        .as_ref()
        .and_then(|browser| browser.can_back)
        .unwrap_or(false);
    let can_forward = state
        .browser
        .as_ref()
        .and_then(|browser| browser.can_forward)
        .unwrap_or(false);
    let url = state
        .browser
        .as_ref()
        .and_then(|browser| browser.url.clone())
        .unwrap_or_default();
    let back_title = shared_word("gui.br.back", "Back");
    let forward_title = shared_word("gui.br.forward", "Forward");
    let reload_title = if loading {
        shared_word("gui.br.stop", "Stop loading")
    } else {
        shared_word("gui.br.reload", "Reload")
    };
    let mut nav = row().gap(2.0).shrink();
    nav = nav
        .child(browser_icon_button(
            "browser-back",
            &icons::CHEVRON_LEFT,
            back_title.as_str(),
            started && can_back && !state.browser_busy,
            |s: &mut State| s.browser_nav("back"),
        ))
        .child(browser_icon_button(
            "browser-forward",
            &icons::CHEVRON_LEFT,
            forward_title.as_str(),
            started && can_forward && !state.browser_busy,
            |s: &mut State| s.browser_nav("forward"),
        ))
        .child(browser_icon_button(
            "browser-reload",
            if loading {
                &icons::CLOSE
            } else {
                &icons::RELOAD
            },
            reload_title.as_str(),
            started && !state.browser_busy,
            move |s: &mut State| s.browser_nav(if loading { "stop" } else { "reload" }),
        ));
    let placeholder = shared_word("gui.br.url_ph", "Enter a URL");
    let focused = state.browser_url_focused;
    let address = text_input(
        &state.browser_url,
        TextStyle::new(11.5, 450.0).mono().lh(18.0),
    )
    .key("browser-url")
    .single_line()
    .label(placeholder.clone())
    .grow(1.0)
    .min_w(0.0)
    .h(28.0)
    .px(0.0)
    .color(color(TEXT))
    .placeholder(placeholder, color(MUTED))
    .select_all_on_focus(true)
    .on_edit(|s: &mut State| &mut s.browser_url)
    .on_submit(|s: &mut State, tx: &mut rune::Tx| {
        s.browser_open_url();
        tx.blur();
    })
    .on_input_key(|s: &mut State, event: &rune::KeyEvent, tx: &mut rune::Tx| {
        s.browser_addr_key(event, tx)
    })
    .on_focus_change(|s: &mut State, focused, _| s.browser_addr_focus(focused));
    let url_box = row()
        .key("browser-url-box")
        .grow(1.0)
        .min_w(0.0)
        .h(28.0)
        .px(8.0)
        .gap(4.0)
        .center_y()
        .radius(8.0)
        .fill(color(if focused { INK } else { PANEL }))
        .border_sides([1.0; 4], color(if focused { FOCUS_WARM } else { LINE }))
        .child(browser_security_icon(&url))
        .child(address);
    let mut bar = row()
        .key("browser-bar")
        .w_full()
        .px(8.0)
        .py(7.0)
        .gap(6.0)
        .center_y()
        .fill(color(INK))
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(nav)
        .child(url_box);
    if strip {
        let popout_title = shared_word("gui.br.popout", "Open in a real window");
        bar = bar.child(browser_icon_button(
            "browser-pop-out",
            &icons::POPOUT,
            popout_title.as_str(),
            !state.browser_busy,
            |s: &mut State| s.browser_mode(true),
        ));
    }
    if started {
        let close_title = shared_word("gui.br.close", "Close the browser");
        bar = bar.child(browser_icon_button(
            "browser-close-surface",
            &icons::CLOSE,
            close_title.as_str(),
            !state.browser_busy,
            State::browser_close_surface,
        ));
    }
    bar
}

fn browser_progress() -> El {
    let animated = motion_allowed();
    let mut track = row()
        .key("browser-progress")
        .w_full()
        .h(2.0)
        .fill(Color::TRANSPARENT)
        .clip_soft(0.0);
    let mut bar = el().h_full().radius(2.0).fill(color(AMBER));
    if animated {
        bar = bar
            .w_frac(0.34)
            .looping(LoopSpec::slide(1.1, [-1.1, 0.0], [4.0, 0.0]).easing(Easing::LINEAR));
    } else {
        bar = bar.w_full().fill(color(AMBER).alpha(0.45));
    }
    track = track.child(bar);
    track
}

fn browser_note_box(key: &str, title: &str, body: &str) -> El {
    col()
        .key(key)
        .w_full()
        .padding(18.0)
        .pt(16.0)
        .gap(9.0)
        .items_start()
        .child(label(title, 13.0, 600.0, TEXT))
        .child(label(body, 12.0, 450.0, MUTED).wrap_anywhere())
}

fn browser_session_pages(state: &State) -> Option<El> {
    let pages: Vec<&crate::app::PageRow> = state.session_pages.iter().take(8).collect();
    if pages.is_empty() {
        return None;
    }
    let mut list = col().key("browser-pages").w_full().gap(0.0);
    for page in pages {
        let open = page.url.clone();
        let shown = browser_url_label(&page.url);
        let mut row_el = row()
            .key(format!("browser-page-{}", page.url))
            .role("button")
            .label(page.url.as_str())
            .focusable(true)
            .w_full()
            .min_w(0.0)
            .center_y()
            .gap(9.0)
            .px(12.0)
            .py(8.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
            .hover_fill(color(RAISED))
            .child(glyph(&icons::BROWSER, 14.0, FAINT))
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(2.0)
                    .child(label(shown.as_str(), 12.5, 450.0, TEXT).truncate())
                    .child(
                        text(if page.kind == "search" {
                            shared_word("gui.ws.web_searched", "Searched")
                        } else {
                            shared_word("gui.ws.web_fetched", "Fetched")
                        })
                        .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
                        .color(color(FAINT)),
                    ),
            )
            .child(glyph(&icons::POPOUT, 14.0, MUTED))
            .on_press(move |s: &mut State| s.browser_open_page(open.clone()));
        let copy_url = page.url.clone();
        let copy_label = shared_word("gui.ws.copy_url", "Copy link");
        row_el = row_el.child(
            row()
                .key(format!("browser-page-copy-{}", page.url))
                .role("button")
                .label(copy_label.as_str())
                .help(copy_label.clone())
                .focusable(true)
                .size(24.0, 24.0)
                .center()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::COPY, 13.0, MUTED))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.copy_url(&copy_url, tx);
                }),
        );
        list = list.child(row_el);
    }
    Some(list)
}

fn browser_idle(state: &State) -> El {
    let title = shared_word("gui.br.idle", "No page open");
    let body = shared_word(
        "gui.br.idle_w",
        "Type a URL above, or ask Raven to open one. You and Raven share this browser - either of you can click, and the other sees it.",
    );
    let mut note = browser_note_box("browser-idle", title.as_str(), body.as_str());
    if let Some(error) = state
        .browser_error
        .as_ref()
        .filter(|error| !error.trim().is_empty())
    {
        note = note.child(label(error.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
    }
    if let Some(pages) = browser_session_pages(state) {
        note = note.child(pages);
    } else {
        note = note.child(label(
            shared_word("gui.ws.no_web", "No pages yet").as_str(),
            12.0,
            450.0,
            MUTED,
        ));
    }
    note
}

fn browser_popped(state: &State) -> El {
    let title = shared_word("gui.br.popped", "Open in its own window");
    let body = shared_word(
        "gui.br.popped_w",
        "The page is running in a real Chromium window - native scrolling and typing, and Raven keeps driving the same session. Logins carry over.",
    );
    let back = shared_word("gui.br.popin", "Bring it back into the panel");
    col()
        .key("browser-popped")
        .w_full()
        .padding(18.0)
        .pt(16.0)
        .gap(9.0)
        .items_start()
        .child(label(title.as_str(), 13.0, 600.0, TEXT))
        .child(label(body.as_str(), 12.0, 450.0, MUTED).wrap_anywhere())
        .child(button(
            "browser-show-here",
            back.as_str(),
            false,
            !state.browser_busy,
            |s: &mut State| s.browser_mode(false),
        ))
}

fn browser_mini_button(
    key: &str,
    title: &str,
    primary: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let (bg, ink) = if !enabled {
        (RAISED, FAINT)
    } else if primary {
        (GOLD, INK_ON_AMBER)
    } else {
        (PANEL, TEXT)
    };
    let control = row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .focusable(enabled)
        .disabled(!enabled)
        .h(28.0)
        .px(11.0)
        .center()
        .radius(6.0)
        .fill(color(bg))
        .hover_fill(color(if primary { GOLD } else { HOVER }))
        .press_scale(0.97)
        .child(label(title.as_str(), 12.0, 600.0, ink));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn browser_error_panel(state: &State, error: &str) -> El {
    let title = shared_word("gui.br.error", "This page could not be opened");
    let retry = shared_word("gui.plug.retry", "Retry");
    let cancel = shared_word("gui.cancel", "Cancel");
    let panel = col()
        .key("browser-error")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .center()
        .gap(10.0)
        .padding(24.0)
        .fill(color(INK))
        .child(label(title.as_str(), 13.5, 600.0, TEXT))
        .child(
            label(error, 12.0, 450.0, MUTED)
                .wrap_anywhere()
                .max_w(460.0)
                .center(),
        );
    let actions = row()
        .gap(8.0)
        .child(browser_mini_button(
            "browser-error-retry",
            retry.as_str(),
            true,
            !state.browser_busy,
            State::browser_retry,
        ))
        .child(browser_mini_button(
            "browser-error-cancel",
            cancel.as_str(),
            false,
            true,
            State::browser_dismiss_error,
        ));
    panel.child(actions)
}

fn browser_stage(state: &State) -> El {
    let mut stage = col()
        .key("browser-stage")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .fill(color(STAGE_BG))
        .clip_soft(0.0)
        .focusable(true)
        .on_key(|s: &mut State, event: &rune::KeyEvent, tx: &mut rune::Tx| {
            s.browser_key_event(event, tx)
        })
        .on_drag(|s: &mut State, d: &mut rune::Drag, _| {
            let Some((px, py)) = crate::app::browser_stage_point(d.x, d.y, d.w, d.h) else {
                return;
            };
            match d.phase {
                rune::Phase::Down => s.browser_pointer("down", px, py, d.clicks),
                rune::Phase::Move => s.browser_pointer("move", px, py, 1),
                rune::Phase::Up => {
                    if !d.cancelled() {
                        s.browser_pointer("up", px, py, d.clicks);
                    }
                }
            }
        })
        .on_wheel(|s: &mut State, event: rune::WheelEvent, _| {
            if event.dx.abs() < 0.01 && event.dy.abs() < 0.01 {
                return false;
            }
            s.browser_wheel(-event.dx, -event.dy);
            true
        });
    if let Some(pixels) = &state.browser_pixels {
        stage = stage.child(el().w_full().h_full().pixels_fit(pixels, SurfaceFit::Fit));
    } else {
        let waiting = shared_word("gui.br.waiting", "Rendering...");
        stage = stage.child(
            col()
                .key("browser-waiting")
                .w_full()
                .h_full()
                .center()
                .child(label(waiting.as_str(), 12.0, 450.0, FAINT)),
        );
    }
    if let Some(note) = state
        .browser_status
        .as_ref()
        .filter(|note| !note.trim().is_empty())
    {
        stage = stage.child(
            row()
                .key("browser-note")
                .pin(None, None, Some(10.0), Some(10.0))
                .max_w(320.0)
                .px(9.0)
                .py(5.0)
                .radius(7.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(LINE_SOFT))
                .child(label(note.as_str(), 11.5, 450.0, MUTED).wrap_anywhere()),
        );
    }
    stage
}

fn browser_page(state: &State) -> El {
    let mut body = col()
        .key("browser-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0);
    if state.browser_absent {
        let title = shared_word("gui.br.absent_h", "No browser on this server");
        let message = shared_word(
            "gui.br.absent",
            "This server has no built-in browser; links open in your own.",
        );
        return col()
            .key("browser-page")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .fill(color(INK))
            .child(body.child(browser_note_box(
                "browser-absent",
                title.as_str(),
                message.as_str(),
            )));
    }
    let Some(browser) = state.browser.as_ref() else {
        return col()
            .key("browser-page")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .fill(color(INK))
            .child(body.child(browser_idle(state)));
    };
    if browser.available == Some(false) {
        let title = shared_word("gui.br.unavail", "The browser is not installed");
        let message = shared_word(
            "gui.br.unavail_w",
            "Raven drives a real Chromium for this panel and for its browser tools. The browser runtime is not available on the gateway host.",
        );
        let mut note = browser_note_box("browser-unavailable", title.as_str(), message.as_str());
        if let Some(reason) = browser
            .reason
            .as_ref()
            .filter(|reason| !reason.trim().is_empty())
        {
            note = note.child(label(reason.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
        }
        return col()
            .key("browser-page")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .fill(color(INK))
            .child(body.child(note));
    }
    let started = browser.started.unwrap_or(false);
    let headful = browser.headful.unwrap_or(false);
    let loading = browser.loading.unwrap_or(false);
    let strip = started && !headful;
    if strip {
        body = body.child(browser_tab_strip(
            state,
            state.browser_tabs.as_deref().unwrap_or_default(),
        ));
    }
    body = body.child(browser_bar(state, strip, loading));
    if loading {
        body = body.child(browser_progress());
    }
    if !started {
        body = body.child(browser_idle(state));
    } else if let Some(error) = state
        .browser_error
        .as_ref()
        .filter(|error| !error.trim().is_empty())
    {
        body = body.child(browser_error_panel(state, error));
    } else if headful {
        body = body.child(browser_popped(state));
    } else {
        body = body.child(browser_stage(state));
    }
    col()
        .key("browser-page")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .fill(color(INK))
        .child(body)
}

fn about_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-about-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(20.0)
        .gap(14.0)
        .fill(color(PANEL));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let version_title = shared_word("gui.settings.about.version", "Version");
    let version = state
        .version
        .as_ref()
        .map(|(raven, _, _)| raven.trim())
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| shared_word("gui.settings.about.version_unknown", "Unknown"));
    panel = panel.child(
        row()
            .key("about-version-row")
            .w_full()
            .center_y()
            .gap(10.0)
            .child(label(version_title.as_str(), 13.0, 600.0, TEXT))
            .child(
                label(version.as_str(), 13.0, 450.0, MUTED)
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap_anywhere(),
            ),
    );

    let update_title = shared_word("gui.settings.about.update", "Update");
    let check_label = if state.checking_update {
        shared_word("gui.settings.about.checking", "Checking")
    } else if state.update_check_note == Some("latest") {
        shared_word("gui.settings.about.latest", "Up to date")
    } else if state.update_check_note == Some("failed") {
        shared_word("gui.settings.about.check_fail", "Check failed")
    } else {
        shared_word("gui.settings.about.check", "Check for updates")
    };
    let mut update_controls = row().gap(8.0).center_y().child(button(
        "about-check-update",
        check_label.as_str(),
        false,
        !state.checking_update,
        State::check_update,
    ));
    if state.upgrade_known() {
        let upgrade_word = shared_word("gui.settings.about.upgrade", "Upgrade to");
        let upgrade_title = match state.upgrade_latest() {
            Some(latest) => format!("{upgrade_word} {latest}"),
            None => upgrade_word,
        };
        update_controls = update_controls.child(button(
            "about-upgrade",
            upgrade_title.as_str(),
            true,
            !state.upgrade_busy,
            State::ask_upgrade,
        ));
    }
    panel = panel.child(
        row()
            .key("about-update-row")
            .w_full()
            .center_y()
            .justify_between()
            .gap(10.0)
            .child(label(update_title.as_str(), 13.0, 600.0, TEXT))
            .child(update_controls),
    );

    let repo = "https://github.com/EverMind-AI/Raven";
    let github_title = shared_word("gui.settings.about.github", "GitHub");
    panel = panel.child(
        row()
            .key("about-github-row")
            .w_full()
            .center_y()
            .gap(10.0)
            .child(label(github_title.as_str(), 13.0, 600.0, TEXT))
            .child(
                row()
                    .key("about-open-repo")
                    .role("button")
                    .label(repo)
                    .focusable(true)
                    .grow(1.0)
                    .min_w(0.0)
                    .child(label(repo, 13.0, 450.0, GOLD).wrap_anywhere())
                    .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(repo, tx)),
            ),
    );

    let go_label = if !state.host_is_local {
        shared_word("gui.settings.copy_path", "Copy path")
    } else {
        match state.host_platform.as_str() {
            "mac" => shared_word("gui.ws.reveal_finder", "Reveal in Finder"),
            "windows" => shared_word("gui.ws.reveal_explorer", "Show in File Explorer"),
            _ => shared_word("gui.ws.reveal_folder", "Show in file manager"),
        }
    };
    let local = state.host_is_local;
    let path_row = |key: &str, button_key: &str, title: &str, path: &str, place: &'static str| {
        let path_owned = path.to_owned();
        let go = go_label.clone();
        row()
            .key(key)
            .w_full()
            .center_y()
            .gap(10.0)
            .child(label(title, 13.0, 600.0, TEXT))
            .child(
                label(path, 13.0, 450.0, MUTED)
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap_anywhere(),
            )
            .child(
                row()
                    .key(button_key)
                    .role("button")
                    .label(go.as_str())
                    .help(go.clone())
                    .focusable(true)
                    .focus_ring(2.0, -1.0, color(FOCUS_WARM))
                    .size(24.0, 24.0)
                    .center()
                    .radius(6.0)
                    .border_sides([1.0; 4], Color::TRANSPARENT)
                    .hover_fill(color(SET_PAPER_2))
                    .hover_border(color(SET_RULE))
                    .hover_group()
                    .child(glyph(&icons::OPEN_PATH, 14.0, SET_FAINT).group_color(color(SET_INK)))
                    .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                        if local {
                            s.reveal_place(place);
                        } else {
                            s.copy_path(&path_owned, tx);
                        }
                    }),
            )
    };
    let config_title = shared_word("gui.settings.about.config", "Config file");
    panel = panel.child(path_row(
        "about-config-row",
        "about-reveal-config",
        config_title.as_str(),
        state.about_config_path.as_deref().unwrap_or(""),
        "config",
    ));
    let storage_title = shared_word("gui.settings.about.storage", "Storage location");
    panel = panel.child(path_row(
        "about-storage-row",
        "about-reveal-workspace",
        storage_title.as_str(),
        state.about_workspace.as_deref().unwrap_or(""),
        "workspace",
    ));

    panel
}

/// A small switch, as the skill cards wear: a gold track when on, a quiet
/// rail when off, and the knob on the side that says which.
fn switch_control(
    key: &str,
    on: bool,
    label_text: &str,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let name = crate::i18n::localize(label_text.to_owned());
    let mut track = row()
        .key(key)
        .role("switch")
        .label(name.as_str())
        .checked(on)
        .focusable(enabled)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .disabled(!enabled)
        .w(34.0)
        .h(20.0)
        .px(3.0)
        .center_y()
        .radius(10.0)
        .fill(color(if on { GOLD } else { RULE }));
    track = if on {
        track.justify_end()
    } else {
        track.justify_start()
    };
    track = track.child(el().w(14.0).h(14.0).radius(CTL_R).fill(color(BASE)));
    if enabled {
        track.on_press(action)
    } else {
        track
    }
}

/// Whether a skill answers the search box: the name or the description
/// holds the typed words, ignoring case.
fn skill_matches(query: &str, skill: &ExtSkill) -> bool {
    let query = query.trim().to_lowercase();
    if query.is_empty() {
        return true;
    }
    skill.name.to_lowercase().contains(&query) || skill.description.to_lowercase().contains(&query)
}

/// How many skills of a scope are on, and the whole count, the way the web
/// cards count a filtered list: a bare number while every one is on.
fn skill_list_count(skills: &[&ExtSkill]) -> String {
    let on = skills.iter().filter(|skill| !skill.blocked).count();
    let total = skills.len();
    if on == total {
        total.to_string()
    } else {
        crate::i18n::fill(
            "{on} of {total} on",
            &[("on", &on.to_string()), ("total", &total.to_string())],
        )
    }
}

const ST_SCOPE_GLOBAL: Tone = Tone::pair(0x3b72c4, 0x8bc0eb);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum TileTone {
    Blue,
    Amber,
    Moss,
    Clay,
    Plum,
    Teal,
    Slate,
}

struct StTile {
    start: Tone,
    end: Tone,
    fg: Tone,
}

fn tile_style(tone: TileTone) -> StTile {
    match tone {
        TileTone::Blue => StTile {
            start: ST_TILE_BLUE_BG,
            end: ST_TILE_BLUE_END,
            fg: ST_TILE_BLUE_FG,
        },
        TileTone::Amber => StTile {
            start: ST_TILE_AMBER_BG,
            end: ST_TILE_AMBER_END,
            fg: ST_TILE_AMBER_FG,
        },
        TileTone::Moss => StTile {
            start: ST_TILE_MOSS_BG,
            end: ST_TILE_MOSS_END,
            fg: ST_TILE_MOSS_FG,
        },
        TileTone::Clay => StTile {
            start: ST_TILE_CLAY_BG,
            end: ST_TILE_CLAY_END,
            fg: ST_TILE_CLAY_FG,
        },
        TileTone::Plum => StTile {
            start: ST_TILE_PLUM_BG,
            end: ST_TILE_PLUM_END,
            fg: ST_TILE_PLUM_FG,
        },
        TileTone::Teal => StTile {
            start: ST_TILE_TEAL_BG,
            end: ST_TILE_TEAL_END,
            fg: ST_TILE_TEAL_FG,
        },
        TileTone::Slate => StTile {
            start: ST_TILE_SLATE_BG,
            end: ST_TILE_SLATE_END,
            fg: ST_TILE_SLATE_FG,
        },
    }
}

fn category_tone(category: &str) -> TileTone {
    match category {
        "AI-ML" | "MULTIMEDIA" | "WRITING" => TileTone::Plum,
        "AUTH" | "DOC-PROC" | "SECURITY" => TileTone::Clay,
        "COMMS" | "DEV" => TileTone::Blue,
        "DATA" => TileTone::Teal,
        "DEVOPS-INFRA" | "META" | "OTHER" => TileTone::Slate,
        "FRONTEND-UI" | "TESTING" => TileTone::Moss,
        "PRODUCTIVITY" | "WORKFLOW" => TileTone::Amber,
        _ => TileTone::Slate,
    }
}

fn hash_tone(seed: &str) -> TileTone {
    const PALETTE: [TileTone; 6] = [
        TileTone::Blue,
        TileTone::Amber,
        TileTone::Moss,
        TileTone::Plum,
        TileTone::Teal,
        TileTone::Clay,
    ];
    let mut h: u32 = 0;
    for unit in seed.encode_utf16() {
        h = h.wrapping_mul(31).wrapping_add(u32::from(unit));
    }
    PALETTE[(h % 6) as usize]
}

fn skill_tone(name: &str) -> TileTone {
    hash_tone(name)
}

fn mcp_tone(name: &str) -> TileTone {
    hash_tone(&format!("mcp:{name}"))
}

fn plugin_tone(name: &str) -> TileTone {
    hash_tone(&format!("pkg:{name}"))
}

fn tool_tone(id: &str) -> TileTone {
    match id {
        "web_search" => TileTone::Blue,
        "web_fetch" => TileTone::Teal,
        "image_generate" => TileTone::Plum,
        "text_to_speech" => TileTone::Amber,
        "video_generate" => TileTone::Clay,
        "understand_media" => TileTone::Moss,
        _ => TileTone::Slate,
    }
}

/// The advance of Inter Regular's `0` glyph in em, the CSS `ch` unit the web
/// client's text measures are set in.
const CH_UNIT: f32 = 1292.0 / 2048.0;

fn ch_units(size: f32, count: f32) -> f32 {
    size * count * CH_UNIT
}

fn plain(value: impl Into<String>, size: f32, weight: f32, ink: Tone) -> El {
    let value = value.into();
    text(value.clone())
        .font(TextStyle::new(size, weight).lh(size * 1.5))
        .color(color(ink))
        .help_when_truncated(value)
}

fn plain_mono(value: impl Into<String>, size: f32, weight: f32, ink: Tone) -> El {
    let value = value.into();
    text(value.clone())
        .font(TextStyle::new(size, weight).mono().lh(size * 1.5))
        .color(color(ink))
        .help_when_truncated(value)
}

fn st_tile(tone: TileTone, size: f32, icon: &'static Icon, icon_size: f32) -> El {
    let style = tile_style(tone);
    let (dim, radius) = if size <= 31.0 {
        (30.0, 8.0)
    } else if size >= 40.0 {
        (42.0, 12.0)
    } else {
        (36.0, 10.0)
    };
    col()
        .size(dim, dim)
        .center()
        .radius(radius)
        .linear_gradient(
            155f32.to_radians(),
            [(0.0, color(style.start)), (1.0, color(style.end))],
        )
        .border_sides([1.0; 4], color(RING))
        .child(glyph(icon, icon_size, style.fg))
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum PillTone {
    Neutral,
    Hub,
    Ok,
    Bad,
    Warn,
    Teal,
    Blue,
    Mono,
}

fn st_pill(value: impl Into<String>, tone: PillTone) -> El {
    let value = value.into();
    let weight = match tone {
        PillTone::Neutral | PillTone::Mono => 500.0,
        _ => 600.0,
    };
    let (bg, fg) = match tone {
        PillTone::Neutral => (color(RAISED), MUTED),
        PillTone::Hub | PillTone::Warn => (color(WARM).alpha(0.18), GOLD),
        PillTone::Ok => (color(MOSS).alpha(0.13), MOSS),
        PillTone::Bad => (color(CLAY).alpha(0.13), CLAY),
        PillTone::Teal => (color(ST_TILE_TEAL_FG).alpha(0.14), ST_TILE_TEAL_FG),
        PillTone::Blue => (color(ST_TILE_BLUE_FG).alpha(0.14), ST_TILE_BLUE_FG),
        PillTone::Mono => (color(RAISED), MUTED),
    };
    let label_el = if tone == PillTone::Mono {
        plain_mono(value, 11.0, weight, fg)
    } else {
        plain(value, 11.0, weight, fg)
    };
    row()
        .px(7.0)
        .py(1.0)
        .gap(4.0)
        .center_y()
        .radius(if tone == PillTone::Mono { 6.0 } else { 99.0 })
        .fill(bg)
        .child(label_el)
}

fn status_dot(ink: Tone) -> El {
    el().size(6.0, 6.0).radius(3.0).fill(color(ink))
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum StButtonStyle {
    Normal,
    Primary,
    Ghost,
    Danger,
}

fn st_button(
    key: &str,
    title: &str,
    style: StButtonStyle,
    small: bool,
    enabled: bool,
    icon: Option<&'static Icon>,
) -> El {
    let (height, px, size, radius) = if small {
        (27.0, 10.0, 12.5, 7.0)
    } else {
        (32.0, 13.0, 13.0, 8.0)
    };
    let (bg, border, ink) = match style {
        StButtonStyle::Normal => (color(PAPER), color(RULE), TEXT),
        StButtonStyle::Primary => (color(ST_GO), color(ST_GO), ST_GO_INK),
        StButtonStyle::Ghost => (Color::TRANSPARENT, Color::TRANSPARENT, MUTED),
        StButtonStyle::Danger => (Color::TRANSPARENT, color(CLAY).alpha(0.35), CLAY),
    };
    let mut control = row()
        .key(key)
        .role("button")
        .label(title.to_owned())
        .focusable(enabled)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .disabled(!enabled)
        .h(height)
        .px(px)
        .gap(6.0)
        .center()
        .radius(radius)
        .border_layout()
        .fill(bg)
        .border_sides([1.0; 4], border);
    control = match style {
        StButtonStyle::Normal => control.hover_border(color(AMBER)),
        StButtonStyle::Primary => control.hover_brightness(1.1),
        StButtonStyle::Ghost => control
            .hover_group()
            .hover_fill(color(RAISED))
            .hover_border(Color::TRANSPARENT),
        StButtonStyle::Danger => control
            .hover_fill(color(CLAY).alpha(0.09))
            .hover_border(color(CLAY)),
    };
    let tint = |el: El| -> El {
        if style == StButtonStyle::Ghost {
            el.group_color(color(TEXT))
        } else {
            el
        }
    };
    if let Some(icon) = icon {
        control = control.child(tint(glyph(icon, if small { 13.0 } else { 14.0 }, ink)));
    }
    control = control.child(tint(plain(title, size, 500.0, ink)));
    if !enabled {
        control = control.opacity(0.4);
    }
    control
}

fn st_icon_button(key: &str, icon: &'static Icon, title: &str, enabled: bool) -> El {
    let mut control = row()
        .key(key)
        .role("button")
        .label(title.to_owned())
        .focusable(enabled)
        .focus_ring(2.0, 1.0, color(FOCUS_WARM))
        .disabled(!enabled)
        .size(28.0, 28.0)
        .center()
        .radius(8.0)
        .border_layout()
        .border_sides([1.0; 4], Color::TRANSPARENT)
        .hover_group()
        .hover_fill(color(RAISED))
        .help(title.to_owned())
        .child(glyph(icon, 15.0, FAINT).group_color(color(TEXT)));
    if !enabled {
        control = control.opacity(0.55);
    }
    control
}

fn field_shell(input: El) -> El {
    col()
        .grow(1.0)
        .min_w(0.0)
        .radius(CTL_R)
        .fill(color(SET_PAPER))
        .border_sides([1.0; 4], color(SET_CONTROL))
        .child(input)
}

fn st_switch(
    key: &str,
    on: bool,
    label_text: &str,
    hint: Option<&str>,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let spoken = match hint {
        Some(hint) if !hint.is_empty() => coloned(&label_text, hint),
        _ => label_text.to_owned(),
    };
    let mut track = row()
        .key(key)
        .role("switch")
        .label(spoken)
        .checked(on)
        .focusable(enabled)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .disabled(!enabled)
        .w(34.0)
        .h(19.0)
        .px(1.0)
        .center_y()
        .radius(9.5)
        .border_layout()
        .fill(color(if on { SET_ACCENT_2 } else { RAISED }))
        .border_sides([1.0; 4], color(if on { SET_ACCENT_2 } else { RULE }));
    track = if on {
        track.justify_end()
    } else {
        track.justify_start()
    };
    let knob = el().size(15.0, 15.0).radius(7.5).fill(color(PAPER));
    let knob = if on {
        knob
    } else {
        knob.box_shadow(shadow(1.0, 2.0, 0.0, Color::srgb_u8(0, 0, 0).alpha(0.22)))
    };
    track = track.child(knob);
    if let Some(hint) = hint {
        track = track.help(hint.to_owned());
    }
    if !enabled {
        track = track.opacity(0.5);
    } else {
        track = track.on_press(action);
    }
    track
}

fn st_fixed_switch(key: &str, on: bool, label_text: &str) -> El {
    let mut track = row()
        .key(key)
        .role("switch")
        .label(label_text.to_owned())
        .checked(on)
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .w(34.0)
        .h(19.0)
        .px(1.0)
        .center_y()
        .radius(9.5)
        .border_layout()
        .fill(color(if on { RULE } else { RAISED }))
        .border_sides([1.0; 4], color(RULE))
        .opacity(0.45)
        .help(shared_word(
            "gui.skillsTools.tools.builtin_locked",
            "This tool is built in and cannot be switched here.",
        ));
    track = if on {
        track.justify_end()
    } else {
        track.justify_start()
    };
    track.child(el().size(15.0, 15.0).radius(7.5).fill(color(PAPER)))
}

fn st_search_box(
    field: &TextEdit,
    key: &str,
    placeholder: &str,
    width: f32,
    height: f32,
    compact: bool,
    edit: fn(&mut State) -> &mut TextEdit,
) -> El {
    let radius = if compact { 7.0 } else { 9.0 };
    let size = if compact { 12.5 } else { 13.0 };
    row()
        .w(width)
        .h(height)
        .center_y()
        .gap(8.0)
        .px(11.0)
        .radius(radius)
        .border_layout()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .focus_within_ring(1.0, -1.0, color(FOCUS_WARM))
        .child(glyph(&icons::SEARCH, 14.0, FAINT))
        .child(
            text_input(field, TextStyle::new(size, 400.0).lh(size * 1.5))
                .key(key)
                .label(placeholder.to_owned())
                .grow(1.0)
                .min_w(0.0)
                .h((height - 2.0).max(16.0))
                .px(0.0)
                .color(color(TEXT))
                .fill(Color::TRANSPARENT)
                .placeholder(placeholder.to_owned(), color(PH))
                .on_edit(edit),
        )
}

fn st_callout(key: &str, message: &str, bad: bool) -> El {
    row()
        .key(key)
        .w_full()
        .items_start()
        .gap(9.0)
        .padding(10.0)
        .px(13.0)
        .radius(10.0)
        .border_layout()
        .fill(color(if bad { ST_BAD_BG } else { ST_WARN_BG }))
        .border_sides(
            [1.0; 4],
            color(if bad { ST_BAD_LINE } else { ST_WARN_LINE }),
        )
        .child(glyph(&icons::ALERT, 15.0, if bad { CLAY } else { GOLD }).mt(2.0))
        .child(
            plain(message, 12.5, 400.0, if bad { CLAY } else { TEXT })
                .wrap_anywhere()
                .grow(1.0)
                .min_w(0.0),
        )
}

fn st_inline_err(key: &str, text: &str) -> El {
    plain(text, 12.5, 400.0, CLAY)
        .key(key)
        .role("alert")
        .wrap_anywhere()
}

fn st_eyebrow(label_text: &str, count: Option<&str>, trailing: bool) -> El {
    let mut row_el = row().center_y().gap(8.0).child(
        text(label_text.to_uppercase())
            .font(TextStyle::new(11.0, 600.0).mono().lh(16.0).tracking(1.1))
            .color(color(MUTED)),
    );
    if let Some(count) = count {
        row_el = row_el.child(mono_label(count, 11.0, 500.0, FAINT));
    }
    if trailing {
        row_el = row_el.child(el().grow(1.0).h(1.0).fill(color(LINE_SOFT)));
    }
    row_el
}

fn st_empty_box(
    key: &str,
    icon: &'static Icon,
    title: Option<&str>,
    sub: Option<&str>,
    action: Option<El>,
) -> El {
    let mut box_el = col()
        .key(key)
        .w_full()
        .padding(24.0)
        .py(40.0)
        .gap(8.0)
        .items_center()
        .radius(15.0)
        .border_layout()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .border_dash(4.0, 4.0)
        .child(
            col()
                .size(44.0, 44.0)
                .center()
                .radius(12.0)
                .fill(color(ST_TRAY))
                .mb(4.0)
                .child(glyph(icon, 22.0, FAINT)),
        );
    if let Some(title) = title {
        box_el = box_el.child(plain(title, 14.5, 600.0, TEXT));
    }
    if let Some(sub) = sub {
        box_el = box_el.child(
            plain(sub, 13.0, 400.0, MUTED)
                .wrap_anywhere()
                .max_w(ch_units(13.0, 44.0)),
        );
    }
    if let Some(action) = action {
        box_el = box_el.child(action.mt(8.0));
    }
    box_el
}

fn st_wait_bar(width: f32, height: f32) -> El {
    el().w(width)
        .h(height)
        .radius(6.0)
        .fill(color(TEXT).alpha(0.10))
}

fn naming_bar(key: String, width: f32, height: f32) -> El {
    let word = shared_word("gui.sess.naming", "Naming this session");
    el().key(key)
        .role("status")
        .label(word)
        .w(width)
        .h(height)
        .radius(5.0)
        .linear_gradient(
            std::f32::consts::FRAC_PI_2,
            [
                (0.0, color(TEXT).alpha(0.07)),
                (0.5, color(TEXT).alpha(0.15)),
                (1.0, color(TEXT).alpha(0.07)),
            ],
        )
}

fn grid_columns(avail: f32, min_w: f32, gap: f32) -> (usize, f32) {
    if avail <= 0.0 {
        return (1, min_w.max(120.0));
    }
    let cols = (((avail + gap) / (min_w + gap)).floor() as usize).max(1);
    let cell = ((avail - gap * cols.saturating_sub(1) as f32) / cols as f32).max(120.0);
    (cols, cell)
}

fn card_grid(items: Vec<El>, cols: usize, cell_w: f32, gap: f32) -> El {
    let cols = cols.max(1);
    let _ = cell_w;
    let tracks: Vec<rune::GridTrack> = (0..cols).map(|_| rune::GridTrack::new(0.0, 1.0)).collect();
    let mut grid = el().w_full().gap(gap).grid_columns(&tracks);
    for card in items {
        grid = grid.child(card);
    }
    grid
}

fn tool_call_icon(name: &str, ok: bool) -> &'static Icon {
    if !ok {
        return &icons::ALERT_CIRCLE;
    }
    match name {
        "web_search" | "grep" | "find" | "tool_search" | "tool_call" => &icons::AI_SEARCH,
        "read_file" | "read_skill" => &icons::KNOWLEDGE,
        "use_skill" => &icons::TOOLS,
        "exec" => &icons::DOCUMENT_CODE,
        "write_file" | "edit_file" => &icons::PENCIL_EDIT,
        "web_fetch" => &icons::INTERNET,
        "image_generate" => &icons::IMAGE,
        "text_to_speech" => &icons::VOLUME_HIGH,
        "video_generate" => &icons::VIDEO,
        "understand_media" => &icons::MEMORY,
        _ => &icons::TOOLS,
    }
}

fn tool_icon(tool: &str) -> &'static Icon {
    match tool {
        "web_search" | "web_fetch" => &icons::BROWSER,
        "image_generate" => &icons::IMAGE,
        "text_to_speech" => &icons::VOLUME_HIGH,
        "video_generate" => &icons::VIDEO,
        "understand_media" => &icons::MEMORY,
        _ => &icons::TOOLS,
    }
}

fn skill_dir_path(path: &str) -> String {
    let trimmed = path.trim().trim_end_matches(['/', '\\']);
    trimmed
        .strip_suffix("SKILL.md")
        .map(|dir| dir.trim_end_matches(['/', '\\']).to_owned())
        .unwrap_or_else(|| trimmed.to_owned())
}

fn skill_files(files: &[String]) -> Vec<String> {
    if files.is_empty() {
        vec!["SKILL.md".to_owned()]
    } else {
        files.to_vec()
    }
}

fn skill_install_line(info: &crate::protocol::SkillDetailInfo) -> Option<String> {
    let install = info.install.as_ref()?;
    let now = crate::clock::now();
    let mut parts: Vec<String> = Vec::new();
    if let Some(at) = install.installed_at.as_deref()
        && let Some(when) = crate::clock::parse(at)
    {
        parts.push(crate::clock::stamp(&when, &now));
    }
    if !install.trigger.is_empty() {
        parts.push(match install.trigger.as_str() {
            "use_skill" => crate::i18n::tr("Installed in a session"),
            "auto_inject" => crate::i18n::tr("Installed automatically"),
            "rpc" => crate::i18n::tr("Installed from a client"),
            other => other.to_owned(),
        });
    }
    if let Some(score) = install.score_safety {
        parts.push(crate::i18n::fill(
            "Safety {n}",
            &[("n", &format!("{score:.1}"))],
        ));
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join(" - "))
    }
}

fn active_session_workdir(state: &State) -> Option<String> {
    state
        .selected
        .as_ref()
        .and_then(|session| session.workdir.as_deref())
        .map(str::trim)
        .filter(|dir| !dir.is_empty())
        .map(str::to_owned)
}

fn recent_project_folders(state: &State) -> Vec<(String, String, bool)> {
    let current = active_session_workdir(state);
    let mut seen: Vec<String> = Vec::new();
    let mut out: Vec<(String, String, bool)> = Vec::new();
    let mut add = |path: &str, out: &mut Vec<(String, String, bool)>| {
        let clean = path.trim().to_owned();
        if clean.is_empty() || seen.iter().any(|value| value == &clean) {
            return;
        }
        seen.push(clean.clone());
        let is_current = current.as_deref() == Some(clean.as_str());
        out.push((clean.clone(), workdir_base(&clean).to_owned(), is_current));
    };
    if let Some(dir) = current.as_deref() {
        add(dir, &mut out);
    }
    for session in &state.sessions {
        if out.len() >= 6 {
            break;
        }
        if let Some(dir) = session.workdir.as_deref() {
            add(dir, &mut out);
        }
    }
    out.truncate(6);
    out
}

fn project_picker_focus_key(state: &State) -> String {
    if state.project_browser_open && state.project_browser.is_some() {
        return "skill-project-home".to_owned();
    }
    if !recent_project_folders(state).is_empty() {
        return "skill-project-recent-0".to_owned();
    }
    if state
        .project_browser
        .as_ref()
        .is_some_and(|listing| !listing.roots.is_empty())
        && state.project_show_drives
    {
        return "skill-project-drive-0".to_owned();
    }
    "skill-project-choose".to_owned()
}

fn toggle_picker_focus(s: &mut State, tx: &mut rune::Tx, owner: ProjectPickerOwner) {
    let opening = !(s.project_menu_open && s.picker_owner == Some(owner));
    s.toggle_picker(owner);
    if opening {
        tx.focus(project_picker_focus_key(s), true);
    }
}

fn project_picker(state: &State, owner: ProjectPickerOwner, current_dir: Option<&str>) -> El {
    if !(state.project_menu_open && state.picker_owner == Some(owner)) {
        return col();
    }
    let mut pop = col()
        .key("skill-project-pop")
        .role("dialog")
        .label(shared_word(
            "gui.skillsTools.skills.project_choose",
            "Choose project folder",
        ))
        .w(320.0)
        .max_w(320.0)
        .padding(6.0)
        .gap(2.0)
        .radius(13.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadow(popover_shadow(light_mode()))
        .on_escape(|s: &mut State, _| s.close_project_picker());
    let listing = state.project_browser.as_ref();
    if state.project_browser_open && listing.is_some() && state.project_show_drives {
        let listing = listing.expect("checked");
        pop = pop.child(drives_list(state, listing, owner));
        return pop;
    }
    if state.project_browser_open && listing.is_some() {
        let listing = listing.expect("checked");
        pop = pop.child(folder_browser(state, listing, owner));
        return pop;
    }
    let recents = recent_project_folders(state);
    if !recents.is_empty() {
        pop = pop.child(
            plain(
                shared_word(
                    "gui.skillsTools.skills.project_recent_title",
                    "Recent project folders",
                ),
                11.0,
                600.0,
                FAINT,
            )
            .px(9.0)
            .pt(6.0)
            .pb(4.0),
        );
        for (index, (path, name, is_current)) in recents.into_iter().enumerate() {
            let active = current_dir == Some(path.as_str());
            let choose = path.clone();
            let mut row_el = row()
                .key(format!("skill-project-recent-{index}"))
                .role("button")
                .label(name.clone())
                .focusable(true)
                .w_full()
                .center_y()
                .gap(9.0)
                .px(9.0)
                .py(7.0)
                .radius(8.0)
                .fill(if active {
                    color(ST_TRAY)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(SURFACE))
                .child(glyph(&icons::FOLDER, 14.0, FAINT))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(1.0)
                        .child(
                            row()
                                .gap(6.0)
                                .center_y()
                                .child(plain(name, 13.0, 550.0, TEXT).truncate())
                                .child(if is_current {
                                    st_pill(
                                        shared_word(
                                            "gui.skillsTools.skills.project_current",
                                            "Current session",
                                        ),
                                        PillTone::Teal,
                                    )
                                } else {
                                    row()
                                }),
                        )
                        .child(plain_mono(path, 11.0, 450.0, FAINT).truncate()),
                );
            if active {
                row_el = row_el.child(glyph(&icons::TICK, 14.0, TEXT));
            }
            pop = pop.child(row_el.on_press(move |s: &mut State| {
                s.select_project_dir(Some(choose.clone()));
            }));
        }
        pop = pop.child(el().h(1.0).fill(color(LINE_SOFT)).mx(6.0).my(4.0));
    }
    let choose_label = if state.folder_dialog {
        shared_word(
            "gui.skillsTools.skills.project_browse",
            "Choose another folder...",
        )
    } else {
        shared_word(
            "gui.skillsTools.skills.dir_open_remote",
            "Browse folders...",
        )
    };
    let choose_row = row()
        .key("skill-project-choose")
        .role("button")
        .label(choose_label.clone())
        .focusable(!state.project_picking)
        .disabled(state.project_picking)
        .w_full()
        .center_y()
        .gap(9.0)
        .px(9.0)
        .py(7.0)
        .radius(8.0)
        .hover_fill(color(SURFACE))
        .child(glyph(&icons::FOLDER, 14.0, GOLD))
        .child(plain(choose_label, 13.0, 600.0, GOLD));
    if !state.project_picking {
        pop = pop.child(choose_row.on_press(move |s: &mut State| {
            s.choose_project_folder(owner);
        }));
    } else {
        pop = pop.child(choose_row);
    }
    if let Some(error) = &state.project_browser_error {
        pop = pop.child(
            plain(error.as_str(), 12.0, 450.0, CLAY)
                .px(8.0)
                .py(6.0)
                .wrap_anywhere(),
        );
    }
    pop
}

fn folder_browser(state: &State, listing: &FsDirsReply, owner: ProjectPickerOwner) -> El {
    let workdir = owner == ProjectPickerOwner::Workdir;
    let word = |wd_key: &str, wd_fallback: &str, skills_key: &str, skills_fallback: &str| {
        if workdir {
            shared_word(wd_key, wd_fallback)
        } else {
            shared_word(skills_key, skills_fallback)
        }
    };
    let mut browser = col().w_full().gap(8.0).padding(2.0);
    let home_label = word(
        "gui.wd.home",
        "Home",
        "gui.skillsTools.skills.dir_home",
        "Home directory",
    );
    let up_label = word(
        "gui.wd.up",
        "Up one level",
        "gui.skillsTools.skills.dir_up",
        "Parent folder",
    );
    let drives_label = shared_word("gui.wd.drives", "Drives");
    let parent = listing.parent.clone();
    let home = listing.home.clone();
    let mut nav = row()
        .key("skill-project-browser-nav")
        .w_full()
        .center_y()
        .gap(5.0);
    let mut home_btn = row()
        .key("skill-project-home")
        .role("button")
        .label(home_label.clone())
        .focusable(!state.project_browser_busy)
        .disabled(state.project_browser_busy)
        .size(28.0, 28.0)
        .center()
        .radius(7.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH))
        .help(home_label)
        .child(glyph(&icons::HOME, 14.0, MUTED));
    if !state.project_browser_busy {
        home_btn = home_btn.on_press(move |s: &mut State| {
            s.browse_project_dir_for_owner(Some(home.clone()), owner);
        });
    }
    nav = nav.child(home_btn);
    let enabled_up = parent.is_some() && !state.project_browser_busy;
    let mut up_btn = row()
        .key("skill-project-up")
        .role("button")
        .label(up_label.clone())
        .focusable(enabled_up)
        .disabled(!enabled_up)
        .size(28.0, 28.0)
        .center()
        .radius(7.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH))
        .help(up_label)
        .child(glyph(
            &icons::ARROW_UP_01,
            14.0,
            if enabled_up { MUTED } else { FAINT },
        ));
    if enabled_up {
        let parent = parent.clone().unwrap_or_default();
        up_btn = up_btn.on_press(move |s: &mut State| {
            s.browse_project_dir_for_owner(Some(parent.clone()), owner);
        });
    }
    if !enabled_up {
        up_btn = up_btn.opacity(0.4);
    }
    nav = nav.child(up_btn);
    if !listing.roots.is_empty() {
        nav = nav.child(
            row()
                .key("skill-project-drives")
                .role("button")
                .label(drives_label.clone())
                .focusable(true)
                .size(28.0, 28.0)
                .center()
                .radius(7.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .hover_fill(color(WASH))
                .help(drives_label)
                .child(glyph(&icons::HARD_DRIVE, 14.0, MUTED))
                .on_press(|s: &mut State| s.picker_drives()),
        );
    }
    let typed_label = if workdir {
        shared_word("gui.wd.typed", "Type a folder path")
    } else {
        shared_word("gui.skillsTools.skills.dir_typed", "Folder path")
    };
    nav = nav.child(
        text_input(
            &state.project_path_input,
            TextStyle::new(11.5, 450.0).mono().lh(17.0),
        )
        .key("skill-project-path")
        .label(typed_label.clone())
        .grow(1.0)
        .min_w(0.0)
        .h(28.0)
        .px(8.0)
        .radius(7.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .placeholder(typed_label, color(FAINT))
        .on_edit(|s: &mut State| &mut s.project_path_input)
        .on_submit(|s: &mut State, _| s.go_project_path()),
    );
    browser = browser.child(nav);
    let mut list = col()
        .key("skill-project-browser")
        .w_full()
        .max_h(210.0)
        .gap(2.0)
        .scroll(ScrollSpec::default());
    if listing.entries.is_empty() && !state.project_browser_busy {
        list = list.child(
            plain(
                word(
                    "gui.wd.empty",
                    "No subfolders",
                    "gui.skillsTools.skills.dir_empty",
                    "No subfolders",
                )
                .as_str(),
                12.0,
                450.0,
                FAINT,
            )
            .w_full()
            .py(10.0)
            .center(),
        );
    }
    for (index, entry) in listing.entries.iter().enumerate() {
        let target = entry.path.clone();
        let title = if entry.ok {
            entry.path.clone()
        } else if workdir {
            shared_word(
                "gui.wd.blocked",
                "Not a workspace: Raven's own data is here or beneath it. Its folders may still be.",
            )
        } else {
            shared_word(
                "gui.skillsTools.skills.dir_blocked",
                "This folder cannot be selected",
            )
        };
        list = list.child(
            row()
                .key(format!("skill-project-entry-{index}"))
                .role("button")
                .label(entry.path.clone())
                .focusable(!state.project_browser_busy)
                .disabled(state.project_browser_busy)
                .w_full()
                .center_y()
                .gap(8.0)
                .px(8.0)
                .py(6.0)
                .radius(7.0)
                .hover_fill(color(SURFACE))
                .help(title)
                .opacity(if entry.ok { 1.0 } else { 0.5 })
                .child(glyph(&icons::FOLDER, 14.0, FAINT))
                .child(plain(entry.name.as_str(), 12.5, 450.0, TEXT).truncate())
                .on_press(move |s: &mut State| {
                    s.browse_project_dir_for_owner(Some(target.clone()), owner);
                }),
        );
    }
    if state.project_browser_busy {
        list = list.child(
            plain(
                word(
                    "gui.wd.loading",
                    "Reading the folder...",
                    "gui.skillsTools.skills.dir_loading",
                    "Loading folders...",
                )
                .as_str(),
                12.0,
                450.0,
                FAINT,
            )
            .w_full()
            .py(10.0)
            .center(),
        );
    }
    if let Some(error) = &state.project_browser_error {
        list = list.child(
            plain(error.as_str(), 12.0, 450.0, CLAY)
                .key("skill-project-error")
                .role("alert")
                .px(8.0)
                .py(6.0)
                .wrap_anywhere(),
        );
    }
    browser = browser.child(list);
    let back_label = word(
        "gui.wd.back",
        "Back",
        "gui.skillsTools.skills.dir_back",
        "Back",
    );
    let use_label = if workdir {
        shared_word("gui.wd.use", "Use this folder")
    } else {
        shared_word("gui.skillsTools.skills.dir_use", "Use this folder")
    };
    let use_enabled = listing.ok && !state.project_browser_busy;
    let use_title = if listing.ok {
        listing.path.clone()
    } else if workdir {
        shared_word(
            "gui.wd.blocked",
            "Not a workspace: Raven's own data is here or beneath it. Its folders may still be.",
        )
    } else {
        shared_word(
            "gui.skillsTools.skills.dir_blocked",
            "This folder cannot be selected",
        )
    };
    let mut use_btn = st_button(
        "skill-project-use",
        use_label.as_str(),
        StButtonStyle::Primary,
        false,
        use_enabled,
        None,
    )
    .help(use_title);
    if use_enabled {
        use_btn = use_btn.on_press(State::use_project_folder);
    }
    browser.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .pt(6.0)
            .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
            .child(el().grow(1.0))
            .child(
                st_button(
                    "skill-project-back",
                    back_label.as_str(),
                    StButtonStyle::Ghost,
                    false,
                    true,
                    None,
                )
                .on_press(State::picker_back),
            )
            .child(use_btn),
    )
}

fn drives_list(state: &State, listing: &FsDirsReply, owner: ProjectPickerOwner) -> El {
    let workdir = owner == ProjectPickerOwner::Workdir;
    let mut browser = col().w_full().gap(8.0).padding(2.0);
    let mut list = col()
        .key("skill-project-drives-list")
        .w_full()
        .max_h(210.0)
        .gap(2.0)
        .scroll(ScrollSpec::default());
    for (index, root) in listing.roots.iter().enumerate() {
        let target = root.path.clone();
        let title = if root.ok {
            root.path.clone()
        } else if workdir {
            shared_word(
                "gui.wd.blocked",
                "Not a workspace: Raven's own data is here or beneath it. Its folders may still be.",
            )
        } else {
            shared_word(
                "gui.skillsTools.skills.dir_blocked",
                "This folder cannot be selected",
            )
        };
        list = list.child(
            row()
                .key(format!("skill-project-drive-{index}"))
                .role("button")
                .label(root.path.clone())
                .focusable(!state.project_browser_busy)
                .disabled(state.project_browser_busy)
                .w_full()
                .center_y()
                .gap(8.0)
                .px(8.0)
                .py(6.0)
                .radius(7.0)
                .hover_fill(color(SURFACE))
                .help(title)
                .opacity(if root.ok { 1.0 } else { 0.5 })
                .child(glyph(&icons::HARD_DRIVE, 14.0, FAINT))
                .child(plain(root.name.as_str(), 12.5, 450.0, TEXT).truncate())
                .on_press(move |s: &mut State| {
                    let owner = s.picker_owner.unwrap_or(ProjectPickerOwner::All);
                    s.browse_project_dir_for_owner(Some(target.clone()), owner);
                }),
        );
    }
    if let Some(error) = &state.project_browser_error {
        list = list.child(
            plain(error.as_str(), 12.0, 450.0, CLAY)
                .role("alert")
                .px(8.0)
                .py(6.0)
                .wrap_anywhere(),
        );
    }
    browser = browser.child(list);
    let back_label = if workdir {
        shared_word("gui.wd.back", "Back")
    } else {
        shared_word("gui.skillsTools.skills.dir_back", "Back")
    };
    browser.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .pt(6.0)
            .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
            .child(el().grow(1.0))
            .child(
                st_button(
                    "skill-project-back",
                    back_label.as_str(),
                    StButtonStyle::Ghost,
                    false,
                    true,
                    None,
                )
                .on_press(State::picker_back),
            ),
    )
}

fn project_context_bar(state: &State, dir: &str) -> El {
    let current = active_session_workdir(state);
    let is_current = current.as_deref() == Some(dir);
    let enabled = state
        .project_reply
        .as_ref()
        .map(|reply| reply.project_skills_enabled)
        .unwrap_or(state.project_skills_on);
    let name = workdir_base(dir).to_owned();
    let switch_label = shared_word("gui.skillsTools.skills.project_switch", "Project skills");
    let switch_hint = shared_word(
        "gui.skillsTools.skills.project_switch_scope",
        "Applies to every project",
    );
    let change_label = shared_word("gui.skillsTools.skills.project_change", "Change folder");
    let bar = row()
        .key("skill-project-bar")
        .w_full()
        .center_y()
        .justify_between()
        .gap(14.0)
        .flex_wrap()
        .padding(12.0)
        .px(15.0)
        .radius(14.0)
        .border_layout()
        .linear_gradient(
            std::f32::consts::PI,
            [(0.0, color(ST_PROJ_TINT)), (1.0, color(PAPER))],
        )
        .border_sides([1.0; 4], color(ST_PROJ_BORDER))
        .child(
            row()
                .grow(1.0)
                .min_w(0.0)
                .center_y()
                .gap(12.0)
                .child(st_tile(TileTone::Teal, 30.0, &icons::FOLDER, 15.0))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(1.0)
                        .child(
                            row()
                                .gap(7.0)
                                .center_y()
                                .flex_wrap()
                                .child(plain(name, 13.5, 650.0, TEXT).truncate())
                                .child(st_pill(".agents/skills", PillTone::Mono))
                                .child(if is_current {
                                    st_pill(
                                        shared_word(
                                            "gui.skillsTools.skills.project_current",
                                            "Current session",
                                        ),
                                        PillTone::Teal,
                                    )
                                } else {
                                    row()
                                }),
                        )
                        .child(
                            plain_mono(dir.to_owned(), 11.5, 400.0, MUTED)
                                .mt(2.0)
                                .truncate()
                                .help(dir.to_owned()),
                        ),
                ),
        )
        .child(
            row()
                .center_y()
                .gap(8.0)
                .flex_wrap()
                .child(
                    row()
                        .center_y()
                        .gap(8.0)
                        .padding(4.0)
                        .px(10.0)
                        .radius(9.0)
                        .border_layout()
                        .fill(color(PAPER).alpha(0.75))
                        .border_sides([1.0; 4], color(LINE_SOFT))
                        .child(
                            col()
                                .gap(0.0)
                                .child(
                                    plain(switch_label.clone(), 12.0, 400.0, MUTED)
                                        .font(TextStyle::new(12.0, 400.0).lh(14.4)),
                                )
                                .child(
                                    plain(switch_hint.clone(), 10.0, 400.0, FAINT)
                                        .font(TextStyle::new(10.0, 400.0).lh(12.0)),
                                ),
                        )
                        .child(st_switch(
                            "skill-project-switch",
                            enabled,
                            &switch_label,
                            Some(&switch_hint),
                            !state.ext_busy,
                            move |s: &mut State| {
                                let next = !s
                                    .project_reply
                                    .as_ref()
                                    .map(|reply| reply.project_skills_enabled)
                                    .unwrap_or(s.project_skills_on);
                                s.set_project_skills(next);
                            },
                        )),
                )
                .child(
                    st_button(
                        "skill-project-change",
                        change_label.as_str(),
                        StButtonStyle::Normal,
                        false,
                        !state.project_busy,
                        Some(&icons::FOLDER),
                    )
                    .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                        toggle_picker_focus(s, tx, ProjectPickerOwner::All);
                    }),
                ),
        );
    let mut stack = col().w_full().gap(8.0).child(bar);
    if state.project_menu_open && state.picker_owner == Some(ProjectPickerOwner::All) {
        stack = stack.child(project_picker(state, ProjectPickerOwner::All, Some(dir)));
    }
    stack
}

fn project_empty_card(state: &State) -> El {
    let recents = recent_project_folders(state);
    let title = shared_word(
        "gui.skillsTools.skills.project_empty_title",
        "Select a project directory",
    );
    let desc = shared_word(
        "gui.skillsTools.skills.project_empty_desc",
        "Pick a local project folder to inspect and toggle skills under its .agents/skills directory.",
    );
    let choose_label = shared_word(
        "gui.skillsTools.skills.project_choose",
        "Choose project folder",
    );
    let mut card = col()
        .key("skill-project-empty")
        .w_full()
        .items_center()
        .gap(9.0)
        .padding(24.0)
        .py(28.0)
        .radius(15.0)
        .border_layout()
        .linear_gradient(
            std::f32::consts::PI,
            [(0.0, color(ST_PROJ_TINT)), (1.0, color(PAPER))],
        )
        .border_sides([1.5; 4], color(ST_PROJ_BORDER))
        .border_dash(4.5, 4.5)
        .child(st_tile(TileTone::Teal, 42.0, &icons::FOLDER, 20.0))
        .child(plain(title, 14.5, 650.0, TEXT))
        .child(
            plain(desc, 12.5, 400.0, MUTED)
                .font(TextStyle::new(12.5, 400.0).lh(19.375))
                .wrap_anywhere()
                .max_w(ch_units(12.5, 46.0)),
        );
    let mut choose = st_button(
        "skill-project-choose",
        choose_label.as_str(),
        StButtonStyle::Primary,
        false,
        !state.project_picking,
        Some(&icons::FOLDER),
    );
    if !state.project_picking {
        choose = choose.on_press(move |s: &mut State, tx: &mut rune::Tx| {
            let was_browser = s.project_browser_open;
            s.choose_project_folder(ProjectPickerOwner::All);
            if s.project_browser_open && !was_browser {
                tx.focus("skill-project-home", true);
            }
        });
    }
    card = card.child(
        col()
            .items_center()
            .gap(8.0)
            .mt(4.0)
            .child(choose)
            .child(project_picker(state, ProjectPickerOwner::All, None)),
    );
    if !recents.is_empty() {
        let mut chips = row().gap(6.0).center_y().flex_wrap().justify_center();
        for (index, (path, name, _)) in recents.iter().take(3).enumerate() {
            let choose = path.clone();
            chips = chips.child(
                row()
                    .key(format!("skill-project-chip-{index}"))
                    .role("button")
                    .label(name.clone())
                    .focusable(true)
                    .h(27.0)
                    .px(10.0)
                    .gap(5.0)
                    .center()
                    .radius(99.0)
                    .border_layout()
                    .hover_group_pointer()
                    .fill(color(PAPER))
                    .border_sides([1.0; 4], color(RULE))
                    .hover_border(color(ST_TILE_TEAL_FG))
                    .help(path.clone())
                    .child(glyph(&icons::FOLDER, 13.0, MUTED).group_color(color(ST_TILE_TEAL_FG)))
                    .child(
                        plain(name.as_str(), 12.0, 500.0, TEXT).group_color(color(ST_TILE_TEAL_FG)),
                    )
                    .on_press(move |s: &mut State| {
                        s.select_project_dir(Some(choose.clone()));
                    }),
            );
        }
        card = card.child(
            row()
                .gap(6.0)
                .center_y()
                .justify_center()
                .flex_wrap()
                .mt(6.0)
                .pt(12.0)
                .w_full()
                .max_w(540.0)
                .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
                .child(
                    plain(
                        shared_word("gui.skillsTools.skills.project_recent", "Recent projects:"),
                        11.5,
                        400.0,
                        FAINT,
                    )
                    .mr(2.0),
                )
                .child(chips),
        );
    }
    card
}
const CONFIGURABLE_TOOLS: [&str; 6] = [
    "web_search",
    "web_fetch",
    "image_generate",
    "text_to_speech",
    "video_generate",
    "understand_media",
];

const TOOL_GROUPS: [(&str, &[&str]); 9] = [
    (
        "file",
        &[
            "read_file",
            "write_file",
            "edit_file",
            "list_dir",
            "grep",
            "find",
            "deliver_files",
        ],
    ),
    ("knowledge", &["knowledge_search"]),
    ("run", &["exec", "ops_connection_add"]),
    (
        "net",
        &[
            "web_search",
            "web_fetch",
            "image_search",
            "browser_navigate",
            "browser_snapshot",
            "browser_click",
            "browser_type",
            "browser_press",
            "browser_scroll",
            "browser_tabs",
            "browser_screenshot",
        ],
    ),
    (
        "generate",
        &["image_generate", "text_to_speech", "video_generate"],
    ),
    (
        "collab",
        &[
            "message",
            "spawn",
            "run_subagent_dag",
            "cancel_dag",
            "cancel_subagent",
            "dag_status",
            "resolve_dag_node",
            "ask_user",
            "cron",
            "plugin",
            "raven_config",
        ],
    ),
    (
        "skills",
        &[
            "read_skill",
            "find_skill",
            "use_skill",
            "load_playbook",
            "create_playbook",
        ],
    ),
    ("memory", &["understand_media"]),
    ("search", &["tool_search", "tool_call"]),
];

fn tool_group_title(group: &str) -> &'static str {
    match group {
        "file" => "gui.skillsTools.tools.grp_file",
        "knowledge" => "gui.skillsTools.tools.grp_knowledge",
        "run" => "gui.skillsTools.tools.grp_run",
        "net" => "gui.skillsTools.tools.grp_net",
        "generate" => "gui.skillsTools.tools.grp_generate",
        "collab" => "gui.skillsTools.tools.grp_collab",
        "skills" => "gui.skillsTools.tools.grp_skills",
        "memory" => "gui.skillsTools.tools.grp_memory",
        "search" => "gui.skillsTools.tools.grp_search",
        _ => "gui.skillsTools.tools.grp_file",
    }
}

fn tools_attention(state: &State) -> bool {
    CONFIGURABLE_TOOLS.iter().any(|id| {
        state
            .ext_tools
            .iter()
            .find(|tool| tool.name == *id)
            .is_some_and(|tool| {
                !tool.builtin.unwrap_or(false)
                    && state.tool_enabled(tool)
                    && !tool_blocker(state, id).is_empty()
            })
    })
}

fn mcp_chip(server: &McpServer, busy: bool) -> &'static str {
    if !server.enabled {
        return "none";
    }
    if busy || server.state == "connecting" {
        return "connecting";
    }
    if server.auth.as_deref().is_some_and(|auth| auth != "none")
        && !server.credentialed.unwrap_or(false)
    {
        return "setup";
    }
    if server.state == "connected" {
        return "connected";
    }
    if server.state == "error" || server.state == "auth_required" {
        return "failed";
    }
    "none"
}

fn mcp_attention(state: &State) -> bool {
    state
        .ext_mcp
        .iter()
        .any(|server| matches!(mcp_chip(server, false), "setup" | "failed"))
}

fn pkg_chip(package: &AgentPluginRow) -> &'static str {
    if package.mcp.allowed != package.mcp.live {
        return "restart";
    }
    if !package.problems.is_empty() || !package.mcp.problems.is_empty() {
        return "problem";
    }
    if !package.skills.is_empty() && !package.skills_imported {
        return "unimported";
    }
    "none"
}

fn plugins_attention(state: &State) -> bool {
    state
        .ext_packages
        .iter()
        .any(|package| matches!(pkg_chip(package), "restart" | "problem"))
}

fn skills_tab_slug(tab: SkillsTab) -> &'static str {
    match tab {
        SkillsTab::Skills => "skills",
        SkillsTab::Tools => "tools",
        SkillsTab::Mcp => "mcp",
        SkillsTab::Plugins => "plugins",
    }
}

fn skills_tab_key(
    state: &mut State,
    current: SkillsTab,
    event: &rune::KeyEvent,
    tx: &mut rune::Tx,
) -> bool {
    let order = [
        SkillsTab::Skills,
        SkillsTab::Tools,
        SkillsTab::Mcp,
        SkillsTab::Plugins,
    ];
    let index = order.iter().position(|tab| *tab == current).unwrap_or(0);
    let next = match event.key {
        rune::Key::Right => order[(index + 1) % order.len()],
        rune::Key::Left => order[(index + order.len() - 1) % order.len()],
        rune::Key::Home => order[0],
        rune::Key::End => order[order.len() - 1],
        _ => return false,
    };
    state.set_skills_tab(next);
    tx.focus(format!("skills-tab-{}", skills_tab_slug(next)), true);
    true
}

fn skills_tab_row(state: &State) -> El {
    let label = shared_word("gui.skillsTools.tabs.aria", "Skills & Tools sections");
    let attention_label = shared_word("gui.skillsTools.tabs.attention", "Needs attention");
    let attention = (
        tools_attention(state),
        mcp_attention(state),
        plugins_attention(state),
    );
    let tabs = [
        (
            SkillsTab::Skills,
            shared_word("gui.skillsTools.tabs.skills", "Skills"),
            &icons::AI_CONTENT,
            false,
        ),
        (
            SkillsTab::Tools,
            shared_word("gui.skillsTools.tabs.tools", "Tools"),
            &icons::TOOLS,
            attention.0,
        ),
        (
            SkillsTab::Mcp,
            shared_word("gui.skillsTools.tabs.mcp", "MCP"),
            &icons::PLUG,
            attention.1,
        ),
        (
            SkillsTab::Plugins,
            shared_word("gui.skillsTools.tabs.plugins", "Plugins"),
            &icons::PLUGINS,
            attention.2,
        ),
    ];
    let mut bar = row()
        .key("skills-tabs")
        .role("tablist")
        .label(label)
        .h(40.0)
        .padding(4.0)
        .gap(3.0)
        .center_y()
        .radius(12.0)
        .border_layout()
        .fill(color(ST_SEG_BG))
        .border_sides([1.0; 4], color(RULE));
    for (tab, title, icon, dot) in tabs {
        let selected = state.skills_tab == tab;
        let ink = if selected { TEXT } else { MUTED };
        let spoken = if dot {
            comma_sep(&title, &attention_label)
        } else {
            title.clone()
        };
        let mut control = row()
            .key(format!("skills-tab-{}", skills_tab_slug(tab)))
            .role("tab")
            .label(spoken)
            .checked(selected)
            .focusable(true)
            .h(30.0)
            .px(12.0)
            .gap(6.0)
            .center()
            .radius(8.0)
            .hover_group_pointer()
            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
            .fill(if selected {
                color(SEG_ON)
            } else {
                Color::TRANSPARENT
            });
        if selected {
            control = control.box_shadows_slice(&[
                shadow(1.0, 3.0, 0.0, Color::srgb_u8(30, 24, 16).alpha(0.10)),
                shadow(0.0, 0.0, 1.0, color(RING)),
            ]);
        }
        if dot {
            control = control.help(attention_label.clone());
        }
        control = control
            .child(
                glyph(icon, 14.0, if selected { GOLD } else { MUTED })
                    .opacity(if selected { 1.0 } else { 0.78 })
                    .group_color(color(if selected { GOLD } else { TEXT })),
            )
            .child(plain(title, 13.0, 500.0, ink).group_color(color(TEXT)));
        if tab != SkillsTab::Skills {
            control = control.child(
                el().size(6.0, 6.0)
                    .radius(3.0)
                    .fill(color(CLAY))
                    .a11y_hidden()
                    .opacity(if dot { 1.0 } else { 0.0 }),
            );
        }
        control = control.on_press(move |s: &mut State| s.set_skills_tab(tab));
        control = control.on_key(move |s: &mut State, event, tx| skills_tab_key(s, tab, event, tx));
        bar = bar.child(control);
    }
    bar
}

fn skills_loaded_total(state: &State) -> usize {
    state.ext_skills.len()
        + if state.effective_project_dir().is_some() {
            state
                .project_reply
                .as_ref()
                .map(|reply| reply.project_skills.len())
                .unwrap_or(0)
        } else {
            0
        }
}

fn skills_view_key(
    state: &mut State,
    current: SkillsView,
    event: &rune::KeyEvent,
    tx: &mut rune::Tx,
) -> bool {
    let order = [SkillsView::All, SkillsView::Hub];
    let index = order.iter().position(|view| *view == current).unwrap_or(0);
    let next = match event.key {
        rune::Key::Right => order[(index + 1) % order.len()],
        rune::Key::Left => order[(index + order.len() - 1) % order.len()],
        rune::Key::Home => order[0],
        rune::Key::End => order[order.len() - 1],
        _ => return false,
    };
    state.set_skills_view(next);
    let key = match next {
        SkillsView::All => "skills-view-all",
        SkillsView::Hub => "skills-view-hub",
    };
    tx.focus(key, true);
    true
}

fn skills_view_tabs(state: &State) -> El {
    let aria = shared_word("gui.skillsTools.view.aria", "Skills view");
    let all_count = skills_loaded_total(state).to_string();
    let hub_count = if state.hub_loaded {
        state.hub_total.to_string()
    } else {
        "\u{2014}".into()
    };
    let views = [
        (
            SkillsView::All,
            shared_word("gui.skillsTools.view.all", "All"),
            shared_word("gui.skillsTools.view.all_sub", "Everything installed"),
            all_count,
        ),
        (
            SkillsView::Hub,
            shared_word("gui.skillsTools.view.hub", "Skillhub"),
            shared_word("gui.skillsTools.view.hub_sub", "Market"),
            hub_count,
        ),
    ];
    let mut bar = row()
        .key("skills-view-tabs")
        .role("tablist")
        .label(aria)
        .self_start()
        .h(38.0)
        .padding(3.0)
        .gap(3.0)
        .center_y()
        .radius(10.0)
        .border_layout()
        .fill(color(ST_SEG_BG))
        .border_sides([1.0; 4], color(RULE));
    for (view, label_text, sub, count) in views {
        let selected = state.skills_view == view;
        let key = match view {
            SkillsView::All => "skills-view-all",
            SkillsView::Hub => "skills-view-hub",
        };
        let mut control = row()
            .key(key)
            .role("tab")
            .label(triple(&label_text, &sub, &count))
            .checked(selected)
            .focusable(true)
            .h(30.0)
            .px(12.0)
            .gap(6.0)
            .center()
            .radius(7.0)
            .hover_group_pointer()
            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
            .fill(if selected {
                color(SEG_ON)
            } else {
                Color::TRANSPARENT
            })
            .child(
                plain(
                    label_text,
                    13.0,
                    if selected { 600.0 } else { 500.0 },
                    if selected { TEXT } else { MUTED },
                )
                .group_color(color(TEXT)),
            )
            .child(plain(sub, 12.0, 400.0, FAINT))
            .child(
                text(count)
                    .font(TextStyle::new(11.0, 500.0).mono().lh(16.5))
                    .color(color(FAINT)),
            );
        if selected {
            control =
                control.box_shadow(shadow(1.0, 2.0, 0.0, Color::srgb_u8(0, 0, 0).alpha(0.06)));
        }
        control = control
            .on_press(move |s: &mut State| s.set_skills_view(view))
            .on_key(move |s: &mut State, event, tx| skills_view_key(s, view, event, tx));
        bar = bar.child(control);
    }
    bar
}

fn skill_filter_pill(
    key: &str,
    label_text: &str,
    count: &str,
    selected: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let mut control = row()
        .key(key)
        .role("button")
        .label(spaced(&label_text, count))
        .checked(selected)
        .focusable(true)
        .h(26.0)
        .px(10.0)
        .gap(5.0)
        .center()
        .radius(6.0)
        .hover_group_pointer()
        .fill(if selected {
            color(SEG_ON)
        } else {
            Color::TRANSPARENT
        })
        .child(
            plain(
                label_text,
                12.5,
                if selected { 600.0 } else { 400.0 },
                if selected { TEXT } else { MUTED },
            )
            .group_color(color(TEXT)),
        )
        .child(
            text(count)
                .font(TextStyle::new(11.0, 500.0).mono().lh(16.5))
                .color(color(FAINT)),
        );
    if selected {
        control = control.box_shadow(shadow(1.0, 2.0, 0.0, Color::srgb_u8(0, 0, 0).alpha(0.06)));
    }
    control.on_press(action)
}

fn skill_card(state: &State, skill: &ExtSkill, project_dir: Option<&str>) -> El {
    let name = skill.name.clone();
    let blocked = skill.blocked;
    let project_owned = project_dir.map(str::to_owned);
    let in_project = project_dir.is_some();
    let card_key = if in_project {
        format!("skill-card-project-{name}")
    } else {
        format!("skill-card-{name}")
    };
    let open_key = if in_project {
        format!("skill-open-project-{name}")
    } else {
        format!("skill-open-{name}")
    };
    let switch_key = if in_project {
        format!("skill-switch-project-{name}")
    } else {
        format!("skill-switch-{name}")
    };
    let block_name = name.clone();
    let block_project = project_owned.clone();
    let switch_hint = if in_project {
        Some(shared_word(
            "gui.skillsTools.skills.block_scope_hint",
            "Blocks this name in every scope, other projects included",
        ))
    } else {
        None
    };
    let toggle = st_switch(
        &switch_key,
        !blocked,
        &name,
        switch_hint.as_deref(),
        !state.ext_busy,
        move |s: &mut State| {
            s.set_skill_blocked(&block_name, !blocked, block_project.as_deref());
        },
    );
    let mut tags = row().gap(5.0).center_y().flex_wrap();
    if skill.hub {
        tags = tags.child(st_pill(
            shared_word("gui.skillsTools.skills.hub_tag", "Skill Hub"),
            PillTone::Hub,
        ));
    }
    if skill.always {
        tags = tags.child(st_pill(
            shared_word("gui.skillsTools.skills.always", "Injected every turn"),
            PillTone::Neutral,
        ));
    }
    if in_project {
        tags = tags.child(st_pill(".agents/skills", PillTone::Teal));
    }
    let button_name = name.clone();
    let button_project = project_owned.clone();
    let root_name = name.clone();
    let root_project = project_owned.clone();
    let body = col()
        .w_full()
        .grow(1.0)
        .padding(15.0)
        .px(16.0)
        .pb(13.0)
        .gap(10.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(11.0)
                .child(st_tile(
                    if in_project {
                        TileTone::Teal
                    } else {
                        skill_tone(&name)
                    },
                    30.0,
                    &icons::AI_CONTENT,
                    15.0,
                ))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(3.0)
                        .child(
                            row()
                                .key(&open_key)
                                .role("button")
                                .label(name.clone())
                                .focusable(true)
                                .focus_ring(2.0, -1.0, color(FOCUS_WARM))
                                .min_w(0.0)
                                .on_press(move |s: &mut State| {
                                    s.open_skill_detail(&button_name, button_project.as_deref());
                                })
                                .child(plain_mono(name.as_str(), 13.5, 600.0, TEXT).truncate()),
                        )
                        .child(tags),
                )
                .child(toggle),
        )
        .child(
            plain(skill.description.as_str(), 12.5, 400.0, MUTED)
                .font(TextStyle::new(12.5, 400.0).lh(19.375))
                .w_full()
                .max_lines(2),
        );
    let status_text = shared_word(
        if blocked {
            "gui.skillsTools.skills.disabled"
        } else {
            "gui.skillsTools.skills.active"
        },
        if blocked { "Off" } else { "Active" },
    );
    let mut dot = status_dot(if blocked { FAINT } else { MOSS });
    if blocked {
        dot = dot.opacity(0.6);
    }
    let foot = row()
        .w_full()
        .center_y()
        .justify_between()
        .gap(10.0)
        .padding(9.0)
        .px(16.0)
        .border_layout()
        .fill(color(ST_TRAY))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(ST_TRAY_LINE))
        .child(
            row()
                .center_y()
                .gap(7.0)
                .child(dot)
                .child(plain(status_text, 12.0, 400.0, FAINT)),
        )
        .child(
            row()
                .center_y()
                .gap(3.0)
                .child(
                    plain(
                        shared_word("gui.skillsTools.details", "Details"),
                        12.0,
                        500.0,
                        MUTED,
                    )
                    .group_color(color(TEXT)),
                )
                .child(glyph(&icons::ARROW_RIGHT, 13.0, MUTED).group_color(color(TEXT))),
        );
    col()
        .key(card_key)
        .w_full()
        .role("group")
        .label(name)
        .radius(15.0)
        .border_layout()
        .hover_group_pointer()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .hover_border(color(ST_CARD_HOVER))
        .box_shadow(shadow(
            1.0,
            2.0,
            0.0,
            Color::srgb_u8(35, 28, 18).alpha(0.04),
        ))
        .opacity(if blocked { 0.66 } else { 1.0 })
        .child(body)
        .child(foot)
        .on_press(move |s: &mut State| {
            s.open_skill_detail(&root_name, root_project.as_deref());
        })
}

fn skill_section_head(scope: &str, label_text: &str, count: &str, sub: &str) -> El {
    let dot = match scope {
        "builtin" => GOLD,
        "global" => ST_SCOPE_GLOBAL,
        _ => ST_TILE_TEAL_FG,
    };
    let mut dot_el = el().size(6.0, 6.0).radius(3.0).fill(color(dot));
    if scope == "hub" {
        dot_el = dot_el.box_shadow(shadow(0.0, 0.0, 3.0, color(WARM).alpha(0.20)));
    }
    row()
        .w_full()
        .center_y()
        .gap(8.0)
        .flex_wrap()
        .px(2.0)
        .pt(2.0)
        .child(dot_el)
        .child(plain(label_text, 13.0, 650.0, TEXT))
        .child(
            row()
                .px(7.0)
                .py(1.0)
                .radius(99.0)
                .fill(color(RAISED))
                .child(
                    text(count)
                        .font(TextStyle::new(11.0, 600.0).mono().lh(16.5))
                        .color(color(MUTED)),
                ),
        )
        .child(plain(sub, 12.0, 400.0, FAINT))
}

fn skill_section(
    key: &str,
    scope: &str,
    label_text: &str,
    sub: &str,
    count: &str,
    children: Vec<El>,
) -> El {
    let mut section = col()
        .key(key)
        .w_full()
        .gap(11.0)
        .child(skill_section_head(scope, label_text, count, sub));
    for child in children {
        section = section.child(child);
    }
    section
}

fn skills_all_body(state: &State, width: f32) -> El {
    let dir = state.effective_project_dir();
    let has_project = dir.is_some();
    let builtin_all: Vec<&ExtSkill> = state
        .ext_skills
        .iter()
        .filter(|skill| skill.source == "builtin")
        .collect();
    let global_all: Vec<&ExtSkill> = state
        .ext_skills
        .iter()
        .filter(|skill| skill.source != "builtin")
        .collect();
    let project_all: Vec<&ExtSkill> = if has_project {
        state
            .project_reply
            .as_ref()
            .map(|reply| reply.project_skills.iter().collect())
            .unwrap_or_default()
    } else {
        Vec::new()
    };
    let total_all = builtin_all.len() + global_all.len() + project_all.len();
    let project_count_text = if has_project {
        skill_list_count(&project_all)
    } else {
        "\u{2014}".into()
    };
    let q = state.skill_search.text.trim().to_lowercase();
    let builtin: Vec<&ExtSkill> = builtin_all
        .iter()
        .copied()
        .filter(|skill| skill_matches(&q, skill))
        .collect();
    let global: Vec<&ExtSkill> = global_all
        .iter()
        .copied()
        .filter(|skill| skill_matches(&q, skill))
        .collect();
    let project_rows: Vec<&ExtSkill> = project_all
        .iter()
        .copied()
        .filter(|skill| skill_matches(&q, skill))
        .collect();
    let filters = row()
        .key("skill-filters")
        .role("group")
        .label(shared_word(
            "gui.skillsTools.skills.filter_aria",
            "Filter skills by scope",
        ))
        .h(34.0)
        .padding(3.0)
        .gap(3.0)
        .center_y()
        .radius(9.0)
        .border_layout()
        .fill(color(ST_SEG_BG))
        .border_sides([1.0; 4], color(RULE))
        .child(skill_filter_pill(
            "skill-filter-all",
            &shared_word("gui.skillsTools.skills.filter_all", "All"),
            &total_all.to_string(),
            state.skill_filter == SkillFilter::All,
            |s: &mut State| s.set_skill_filter(SkillFilter::All),
        ))
        .child(skill_filter_pill(
            "skill-filter-builtin",
            &shared_word("gui.skillsTools.skills.builtin", "Built-in"),
            &builtin_all.len().to_string(),
            state.skill_filter == SkillFilter::Builtin,
            |s: &mut State| s.set_skill_filter(SkillFilter::Builtin),
        ))
        .child(skill_filter_pill(
            "skill-filter-global",
            &shared_word("gui.skillsTools.skills.global", "Global"),
            &global_all.len().to_string(),
            state.skill_filter == SkillFilter::Global,
            |s: &mut State| s.set_skill_filter(SkillFilter::Global),
        ));
    let filters = if state.project_unsupported {
        filters
    } else {
        filters.child(skill_filter_pill(
            "skill-filter-project",
            &shared_word("gui.skillsTools.skills.project", "Project"),
            &project_count_text,
            state.skill_filter == SkillFilter::Project,
            |s: &mut State| s.set_skill_filter(SkillFilter::Project),
        ))
    };
    let add_label = shared_word("gui.skillsTools.skills.add", "Add skill");
    let add = st_button(
        "skill-add",
        add_label.as_str(),
        StButtonStyle::Primary,
        false,
        true,
        Some(&icons::PLUS),
    )
    .on_press(|s: &mut State, tx: &mut rune::Tx| {
        let prompt = shared_word(
            "gui.skillsTools.skills.add_prompt",
            "Help me find a skill on Skill Hub and install it. My requirements are as follows:",
        );
        s.add_skill_prompt(&prompt);
        tx.focus("composer", true);
    });
    let toolbar = row()
        .key("skill-toolbar")
        .w_full()
        .center_y()
        .gap(10.0)
        .flex_wrap()
        .child(filters)
        .child(st_search_box(
            &state.skill_search,
            "skill-search",
            &shared_word("gui.skillsTools.skills.search", "Search skills"),
            248.0,
            32.0,
            false,
            |s: &mut State| &mut s.skill_search,
        ))
        .child(el().grow(1.0))
        .child(add);
    let mut page = col()
        .key("skills-all-pane")
        .w_full()
        .gap(18.0)
        .child(toolbar);
    let show_builtin = matches!(state.skill_filter, SkillFilter::All | SkillFilter::Builtin);
    let show_global = matches!(state.skill_filter, SkillFilter::All | SkillFilter::Global);
    let show_project = !state.project_unsupported
        && matches!(state.skill_filter, SkillFilter::All | SkillFilter::Project);
    let (cols, cell_w) = grid_columns(width, 280.0, 14.0);
    if show_builtin && !builtin.is_empty() {
        let cards = builtin
            .iter()
            .map(|skill| skill_card(state, skill, None))
            .collect();
        page = page.child(skill_section(
            "skill-section-builtin",
            "builtin",
            &shared_word("gui.skillsTools.skills.builtin", "Built-in"),
            &shared_word("gui.skillsTools.skills.builtin_sub", "Included with Raven"),
            &skill_list_count(&builtin),
            vec![card_grid(cards, cols, cell_w, 14.0)],
        ));
    }
    if show_global && !global.is_empty() {
        let cards = global
            .iter()
            .map(|skill| skill_card(state, skill, None))
            .collect();
        page = page.child(skill_section(
            "skill-section-global",
            "global",
            &shared_word("gui.skillsTools.skills.global", "Global"),
            &shared_word(
                "gui.skillsTools.skills.global_sub",
                "Available across all conversations",
            ),
            &skill_list_count(&global),
            vec![card_grid(cards, cols, cell_w, 14.0)],
        ));
    }
    if show_project
        && (q.is_empty() || !project_rows.is_empty() || state.skill_filter == SkillFilter::Project)
    {
        let mut children: Vec<El> = Vec::new();
        if let Some(dir) = dir.as_deref() {
            children.push(project_context_bar(state, dir));
            if let Some(error) = &state.project_error {
                children.push(
                    plain(error.as_str(), 12.0, 500.0, CLAY)
                        .key("skill-project-error")
                        .role("alert")
                        .wrap_anywhere(),
                );
            } else if state.project_busy {
                children.push(plain(
                    shared_word("gui.skillsTools.loading", "Loading..."),
                    12.0,
                    450.0,
                    MUTED,
                ));
            } else if !project_rows.is_empty() {
                let cards = project_rows
                    .iter()
                    .map(|skill| skill_card(state, skill, Some(dir)))
                    .collect();
                children.push(card_grid(cards, cols, cell_w, 14.0));
            } else {
                let message = if !q.is_empty() {
                    shared_word("gui.skillsTools.skills.none", "No matching skill")
                } else {
                    shared_word(
                        "gui.skillsTools.skills.project_none",
                        "No project skills found under .agents/skills for this folder",
                    )
                };
                children.push(st_empty_box(
                    "skill-project-empty-state",
                    &icons::FOLDER,
                    Some(&message),
                    None,
                    None,
                ));
            }
        } else {
            children.push(project_empty_card(state));
        }
        page = page.child(skill_section(
            "skill-section-project",
            "project",
            &shared_word("gui.skillsTools.skills.project", "Project"),
            &shared_word(
                "gui.skillsTools.skills.project_sub",
                "From the selected project's .agents/skills",
            ),
            &if has_project {
                skill_list_count(&project_rows)
            } else {
                "\u{2014}".into()
            },
            children,
        ));
    }
    let no_hit = !q.is_empty()
        && (!show_builtin || builtin.is_empty())
        && (!show_global || global.is_empty())
        && (!show_project || project_rows.is_empty());
    if no_hit {
        page = page.child(st_empty_box(
            "skill-no-match",
            &icons::SEARCH,
            None,
            Some(&shared_word(
                "gui.skillsTools.skills.none",
                "No matching skill",
            )),
            None,
        ));
    }
    page
}

fn skills_wait_view(state: &State) -> El {
    let mut wait = col()
        .key("skills-wait")
        .w_full()
        .gap(16.0)
        .role("status")
        .label(shared_word("gui.skillsTools.loading", "Loading..."));
    if state.skills_tab == SkillsTab::Tools {
        let mut grid = row().w_full().gap(12.0).flex_wrap();
        for _ in 0..6 {
            grid = grid.child(
                col()
                    .grow(1.0)
                    .min_w(260.0)
                    .gap(9.0)
                    .padding(13.0)
                    .radius(14.0)
                    .fill(color(PAPER))
                    .border_sides([1.0; 4], color(RULE))
                    .child(
                        row()
                            .center_y()
                            .gap(11.0)
                            .child(st_wait_bar(32.0, 32.0))
                            .child(st_wait_bar(120.0, 13.0)),
                    )
                    .child(st_wait_bar(180.0, 11.0))
                    .child(st_wait_bar(130.0, 11.0)),
            );
        }
        wait = wait.child(grid).child(
            col()
                .w_full()
                .gap(10.0)
                .padding(12.0)
                .radius(15.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .child(st_wait_bar(220.0, 14.0))
                .child(st_wait_bar(300.0, 12.0))
                .child(st_wait_bar(280.0, 12.0)),
        );
        return wait;
    }
    if state.skills_tab == SkillsTab::Plugins {
        let mut grid = row().w_full().gap(16.0).flex_wrap();
        for _ in 0..2 {
            grid = grid.child(
                col()
                    .grow(1.0)
                    .min_w(340.0)
                    .gap(10.0)
                    .padding(15.0)
                    .radius(15.0)
                    .fill(color(PAPER))
                    .border_sides([1.0; 4], color(RULE))
                    .child(
                        row()
                            .center_y()
                            .gap(11.0)
                            .child(st_wait_bar(36.0, 36.0))
                            .child(st_wait_bar(140.0, 14.0)),
                    )
                    .child(st_wait_bar(200.0, 11.0))
                    .child(st_wait_bar(160.0, 11.0)),
            );
        }
        return wait.child(grid);
    }
    if state.skills_tab == SkillsTab::Skills {
        wait = wait.child(
            row()
                .gap(3.0)
                .child(st_wait_bar(148.0, 24.0))
                .child(st_wait_bar(168.0, 24.0)),
        );
    }
    let mut grid = row().w_full().gap(14.0).flex_wrap();
    for _ in 0..6 {
        grid = grid.child(
            col()
                .grow(1.0)
                .min_w(260.0)
                .gap(10.0)
                .padding(15.0)
                .radius(15.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    row()
                        .center_y()
                        .gap(11.0)
                        .child(st_wait_bar(34.0, 34.0))
                        .child(st_wait_bar(130.0, 13.0)),
                )
                .child(st_wait_bar(210.0, 11.0))
                .child(st_wait_bar(160.0, 11.0)),
        );
    }
    wait.child(grid)
}

fn dialog_body_max(layout: Layout) -> f32 {
    ((layout.height - 48.0).max(240.0) - 190.0).max(140.0)
}

fn dialog_sheet_max(layout: Layout) -> f32 {
    (layout.height * 0.82).min(720.0).max(0.0)
}

fn sheet_body_max(layout: Layout) -> f32 {
    (dialog_sheet_max(layout) - 180.0).max(80.0)
}

fn skills_dialog_card(
    key: &str,
    _title: &str,
    layout: Layout,
    max_width: f32,
    close: impl Fn(&mut State) + 'static,
) -> El {
    let width = (layout.width - 32.0).min(max_width).max(0.0);
    let max_h = (layout.height - 48.0).max(0.0);
    col()
        .key(key)
        .role("dialog")
        .label(shared_word("gui.cap_detail", "Capability detail"))
        .w(width)
        .max_w(width)
        .max_h(max_h)
        .radius(16.0)
        .border_layout()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&floating(light_mode()))
        .modal(true, close)
}

fn skills_sheet_card(
    key: &str,
    title: &str,
    layout: Layout,
    close: impl Fn(&mut State) + 'static,
) -> El {
    let width = (layout.width - 32.0).min(560.0).max(0.0);
    let max_h = dialog_sheet_max(layout);
    col()
        .key(key)
        .role("dialog")
        .label(title.to_owned())
        .w(width)
        .max_w(width)
        .max_h(max_h)
        .radius(16.0)
        .border_layout()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&floating(light_mode()))
        .modal(true, close)
}

fn lift_transition(scale: f32, offset: [f32; 2]) -> Transition {
    let absent = Effect {
        scale,
        anchor: rune::Vec2::new(0.5, 0.5),
        offset: rune::Vec2::new(offset[0], offset[1]),
        ..Effect::IDENTITY
    };
    Transition {
        insertion: absent,
        removal: absent,
        ..Transition::identity()
    }
}

fn detail_veil(key: &str, card: El) -> El {
    let mut veil = el()
        .key(key)
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .fill(color(SCRIM_DETAIL))
        .center();
    if motion_allowed() {
        let lift = lift_transition(0.985, [0.0, 10.0]);
        let ease = Easing::cubic(0.22, 0.61, 0.36, 1.0);
        let card = card
            .transition(lift)
            .transition_motion(Curve::tween(0.3, ease), Curve::tween(0.3, ease));
        veil = veil
            .transition(Transition::opacity())
            .transition_opacity_motion(
                Curve::tween(0.22, Easing::EASE),
                Curve::tween(0.22, Easing::EASE),
            )
            .child(card);
    } else {
        veil = veil
            .transition(Transition::none())
            .child(card.transition(Transition::none()));
    }
    veil
}

fn dialog_veil(key: &str, card: El) -> El {
    let mut veil = el()
        .key(key)
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .fill(color(SCRIM_DETAIL))
        .backdrop_blur(3.0)
        .center();
    if motion_allowed() {
        let lift = lift_transition(0.94, [0.0, 8.0]);
        let spring = Easing::cubic(0.18, 1.32, 0.32, 1.0);
        let card = card.transition(lift).transition_motion(
            Curve::tween(0.18, spring),
            Curve::tween(0.15, Easing::EASE_IN),
        );
        veil = veil
            .transition(Transition::opacity())
            .transition_opacity_motion(
                Curve::tween(0.17, Easing::EASE),
                Curve::tween(0.15, Easing::EASE_IN),
            )
            .child(card);
    } else {
        veil = veil
            .transition(Transition::none())
            .child(card.transition(Transition::none()));
    }
    veil
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ConfirmButtonStyle {
    Neutral,
    Primary,
    Danger,
}

fn confirm_sheet_button(
    key: &str,
    title: &str,
    style: ConfirmButtonStyle,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let (fill, hover, ink, border, hover_border, weight) = match style {
        ConfirmButtonStyle::Neutral => (PANEL, RAISED, TEXT, RULE, FAINT, 400.0),
        ConfirmButtonStyle::Primary => (TEXT, TEXT, INK, TEXT, TEXT, 600.0),
        ConfirmButtonStyle::Danger => (CLAY, CLAY, INK_ON_ACCENT, CLAY, CLAY, 600.0),
    };
    row()
        .key(key)
        .role("button")
        .label(title.to_owned())
        .focusable(true)
        .h(33.0)
        .px(14.0)
        .center()
        .radius(8.0)
        .fill(color(fill))
        .hover_fill(color(hover))
        .hover_border(color(hover_border))
        .border_sides([1.0; 4], color(border))
        .press_scale(0.97)
        .child(
            text(title.to_owned())
                .font(TextStyle::new(13.0, weight).lh(19.5))
                .color(color(ink)),
        )
        .on_press(action)
}

/// The shared confirmation sheet: one question for the whole window.
fn app_confirm_dialog(state: &State, width: f32) -> Option<El> {
    let dialog = state.app_confirm.as_ref()?;
    let sheet_width = (width - 48.0).max(0.0).min(420.0);
    let cancel = shared_word("gui.cancel", "Cancel");
    let title = dialog.title.clone();
    let body = dialog.body.clone();
    let confirm_label = dialog.label.clone();
    let (ok_style, cancel_hidden) = match dialog.tone {
        ConfirmTone::Danger => (ConfirmButtonStyle::Danger, false),
        ConfirmTone::Primary => (ConfirmButtonStyle::Primary, false),
        ConfirmTone::Notice => (ConfirmButtonStyle::Neutral, true),
    };
    let mut foot = row()
        .w_full()
        .justify_end()
        .gap(8.0)
        .px(20.0)
        .pt(20.0)
        .pb(18.0);
    if !cancel_hidden {
        foot = foot.child(confirm_sheet_button(
            "confirm-sheet-cancel",
            cancel.as_str(),
            ConfirmButtonStyle::Neutral,
            |s: &mut State| s.answer_app_confirm(false),
        ));
    }
    if let Some((label, _)) = &dialog.alt {
        foot = foot.child(confirm_sheet_button(
            "confirm-sheet-alt",
            label,
            ConfirmButtonStyle::Neutral,
            State::answer_app_confirm_alt,
        ));
    }
    foot = foot.child(confirm_sheet_button(
        "confirm-sheet-ok",
        confirm_label.as_str(),
        ok_style,
        |s: &mut State| s.answer_app_confirm(true),
    ));
    let card = col()
        .key("confirm-sheet")
        .role("dialog")
        .label(title.as_str())
        .w(sheet_width)
        .max_w(sheet_width)
        .radius(14.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .box_shadow(popover_shadow(light_mode()))
        .modal(true, |s: &mut State| s.answer_app_confirm(false))
        .child(
            col().w_full().px(20.0).pt(18.0).child(
                label(title, 15.0, 600.0, TEXT)
                    .key("confirm-sheet-title")
                    .wrap_anywhere(),
            ),
        )
        .child(
            col().w_full().px(20.0).pt(8.0).child(
                text(body)
                    .key("confirm-sheet-body")
                    .font(TextStyle::new(13.5, 450.0).lh(21.6))
                    .color(color(MUTED))
                    .wrap_anywhere(),
            ),
        )
        .child(foot);
    Some(dialog_veil("confirm-veil", card))
}

fn skills_veil(key: &str, card: El) -> El {
    detail_veil(key, card)
}

fn skill_detail_modal(state: &State, layout: Layout) -> El {
    let info = state.skill_detail.as_ref().map(|detail| &detail.info);
    let name = info
        .map(|info| info.name.as_str())
        .filter(|name| !name.is_empty())
        .unwrap_or(state.skill_detail_name.as_str())
        .to_owned();
    let project_dir = state.skill_detail_project.clone();
    let row_skill: Option<&ExtSkill> = if project_dir.is_some() {
        state
            .project_reply
            .as_ref()
            .and_then(|reply| reply.project_skills.iter().find(|skill| skill.name == name))
    } else {
        state.ext_skills.iter().find(|skill| skill.name == name)
    };
    let blocked = row_skill.is_some_and(|skill| skill.blocked);
    let hub = row_skill.is_some_and(|skill| skill.hub) || info.is_some_and(|info| info.hub);
    let scope = if project_dir.is_some() {
        "project"
    } else if row_skill.is_some_and(|skill| skill.source == "builtin") {
        "builtin"
    } else {
        "global"
    };
    let scope_label = match scope {
        "project" => shared_word("gui.skillsTools.skills.project", "Project"),
        "builtin" => shared_word("gui.skillsTools.skills.builtin", "Built-in"),
        _ => shared_word("gui.skillsTools.skills.global", "Global"),
    };
    let scope_tone = match scope {
        "project" => PillTone::Teal,
        "builtin" => PillTone::Neutral,
        _ => PillTone::Blue,
    };
    let mut tags = row()
        .key("skill-detail-tags")
        .gap(5.0)
        .center_y()
        .flex_wrap();
    if row_skill.is_some() || project_dir.is_some() {
        tags = tags.child(st_pill(scope_label, scope_tone));
    }
    if let Some(dir) = project_dir.as_deref() {
        tags = tags.child(st_pill(workdir_base(dir).to_owned(), PillTone::Mono));
    }
    if let Some(version) = info
        .and_then(|info| info.install.as_ref())
        .map(|install| install.version.as_str())
        .filter(|version| !version.is_empty())
    {
        tags = tags.child(st_pill(version, PillTone::Mono));
    }
    if info.is_some_and(|info| info.always) {
        tags = tags.child(st_pill(
            shared_word("gui.skillsTools.skills.always", "Injected every turn"),
            PillTone::Hub,
        ));
    }
    let mut controls = row().gap(8.0).center_y();
    if row_skill.is_some() {
        let block_name = name.clone();
        let block_project = project_dir.clone();
        controls = controls.child(st_switch(
            "skill-detail-switch",
            !blocked,
            &name,
            None,
            !state.ext_busy,
            move |s: &mut State| {
                s.set_skill_blocked(&block_name, !blocked, block_project.as_deref());
            },
        ));
    }
    controls = controls.child(
        st_icon_button(
            "skill-detail-close",
            &icons::CLOSE,
            &shared_word("gui.close", "Close"),
            true,
        )
        .on_press(State::close_skill_detail),
    );
    let head = row()
        .w_full()
        .center_y()
        .gap(13.0)
        .padding(18.0)
        .px(22.0)
        .pb(16.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(st_tile(
            if project_dir.is_some() {
                TileTone::Teal
            } else {
                skill_tone(&name)
            },
            42.0,
            &icons::AI_CONTENT,
            20.0,
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(
                    plain_mono(name.as_str(), 16.0, 600.0, TEXT)
                        .key("skill-detail-name")
                        .truncate(),
                )
                .child(tags),
        )
        .child(controls);
    let mut content = col().w_full().gap(15.0).padding(18.0).px(22.0).pb(22.0);

    if let Some(info) = info {
        if !info.description.is_empty() {
            content = content.child(
                plain(info.description.as_str(), 13.0, 400.0, MUTED)
                    .font(TextStyle::new(13.0, 400.0).lh(20.8))
                    .wrap_anywhere(),
            );
        }
        let mut files = row().key("skill-detail-files").gap(6.0).flex_wrap();
        for file in skill_files(&info.files) {
            let open_file = file.clone();
            let is_main = file == "SKILL.md";
            files = files.child(
                row()
                    .key(format!("skill-file-{file}"))
                    .gap(6.0)
                    .center_y()
                    .px(9.0)
                    .py(3.0)
                    .pr(6.0)
                    .radius(7.0)
                    .fill(color(ST_TRAY))
                    .border_sides([1.0; 4], color(if is_main { ST_HUB_BORDER } else { RULE }))
                    .child(plain_mono(
                        file.clone(),
                        12.0,
                        if is_main { 500.0 } else { 450.0 },
                        if is_main { TEXT } else { MUTED },
                    ))
                    .child(
                        row()
                            .key(format!("skill-open-file-{file}"))
                            .role("button")
                            .label(shared_fill(
                                "gui.skillsTools.skills.open_file",
                                "Open {file}",
                                &[("file", &file)],
                            ))
                            .focusable(true)
                            .size(22.0, 22.0)
                            .center()
                            .radius(5.0)
                            .hover_fill(color(RAISED))
                            .child(glyph(&icons::LINK_SQUARE, 12.0, FAINT))
                            .on_press(move |s: &mut State| s.open_skill_file(&open_file)),
                    ),
            );
        }
        content = content.child(files);
        if project_dir.is_some() && !info.path.is_empty() {
            content =
                content.child(plain_mono(info.path.clone(), 12.0, 400.0, FAINT).wrap_anywhere());
        }
        if let Some(line) = skill_install_line(info) {
            content = content.child(plain(line, 12.0, 400.0, FAINT));
        }
        let kit = raven_kit(light_mode());
        let code_surface = "skill-detail".to_owned();
        let code_copied = state.code_copied_block(&code_surface);
        let md_style = prose(&kit)
            .body_font(TextStyle::new(13.5, 400.0).lh(22.275))
            .list_item_line_height(22.275);
        content = content.child(
            col()
                .w_full()
                .pt(12.0)
                .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
                .child(
                    Markdown::new(strip_frontmatter(&info.body))
                        .key("skill-detail-markdown")
                        .selectable(true)
                        .wrap_code(true)
                        .code_frame(code_copy_frame(code_surface.clone(), code_copied))
                        .code_frame_key((light_mode(), code_surface, code_copied))
                        .render(&md_style),
                ),
        );
    } else {
        let inner = ((layout.width - 32.0).min(560.0) - 46.0).max(0.0);
        let mut wait = col()
            .key("skill-detail-wait")
            .gap(10.0)
            .py(8.0)
            .role("status")
            .label(shared_word("gui.skillsTools.loading", "Loading..."));
        for width in [0.78, 0.56, 0.88, 0.64] {
            wait = wait.child(st_wait_bar(inner * width, 12.0));
        }
        content = content.child(wait);
    }
    let body = col()
        .key("skill-detail-body")
        .w_full()
        .max_h(sheet_body_max(layout))
        .scroll(ScrollSpec::default())
        .child(content)
        .scroll_bar_styled(overlay_bar());
    let mut footer = row()
        .w_full()
        .center_y()
        .gap(10.0)
        .padding(12.0)
        .px(22.0)
        .fill(color(ST_TRAY))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    if project_dir.is_some() {
        footer = footer.child(plain(
            shared_word(
                "gui.skillsTools.skills.project_foot_note",
                "Project-scoped file - edit or remove in your repository",
            ),
            12.0,
            400.0,
            FAINT,
        ));
    } else if hub && info.is_some() {
        footer = footer.child(
            st_button(
                "skill-detail-uninstall",
                &shared_word("gui.skillsTools.skills.uninstall", "Uninstall"),
                StButtonStyle::Danger,
                false,
                !state.skill_uninstall_busy,
                Some(&icons::TRASH),
            )
            .on_press(State::ask_uninstall_skill),
        );
    }
    footer = footer.child(el().grow(1.0)).child(
        st_button(
            "skill-detail-done",
            &shared_word("gui.skillsTools.done", "Done"),
            StButtonStyle::Normal,
            false,
            true,
            None,
        )
        .on_press(State::close_skill_detail),
    );
    let card = skills_sheet_card(
        "skill-detail-page",
        if name.is_empty() {
            "Skill"
        } else {
            name.as_str()
        },
        layout,
        |s: &mut State| {
            if s.skill_uninstall_confirm {
                s.cancel_uninstall_skill();
            } else {
                s.close_skill_detail();
            }
        },
    )
    .child(head)
    .child(body)
    .child(footer);
    skills_veil("skill-detail-veil", card)
}

fn skill_uninstall_confirm_modal(state: &State, layout: Layout) -> El {
    let name = state
        .skill_detail
        .as_ref()
        .map(|detail| detail.info.name.clone())
        .filter(|name| !name.is_empty())
        .unwrap_or_else(|| state.skill_detail_name.clone());
    let path = state
        .skill_detail
        .as_ref()
        .map(|detail| detail.info.path.clone())
        .filter(|path| !path.is_empty())
        .map(|path| skill_dir_path(&path))
        .filter(|path| !path.is_empty())
        .unwrap_or_else(|| name.clone());
    let title = shared_fill(
        "gui.skillsTools.skills.uninstall_title",
        "Uninstall {name}?",
        &[("name", &name)],
    );
    let body = shared_fill(
        "gui.skillsTools.skills.uninstall_body",
        "Removes the whole directory {path}.",
        &[("path", &path)],
    );
    let card = skills_dialog_card(
        "skill-uninstall-confirm",
        &title,
        layout,
        460.0,
        |s: &mut State| s.cancel_uninstall_skill(),
    )
    .padding(18.0)
    .gap(12.0)
    .child(plain(title.as_str(), 15.0, 600.0, TEXT))
    .child(plain(body.as_str(), 12.5, 450.0, MUTED).wrap_anywhere())
    .child(
        row()
            .w_full()
            .center_y()
            .gap(9.0)
            .child(el().grow(1.0))
            .child(
                st_button(
                    "skill-uninstall-cancel",
                    &shared_word("gui.skillsTools.hub.cancel", "Cancel"),
                    StButtonStyle::Normal,
                    false,
                    !state.skill_uninstall_busy,
                    None,
                )
                .on_press(State::cancel_uninstall_skill),
            )
            .child(
                st_button(
                    "skill-uninstall-confirm-button",
                    &shared_word("gui.skillsTools.hub.remove", "Uninstall"),
                    StButtonStyle::Primary,
                    false,
                    !state.skill_uninstall_busy,
                    None,
                )
                .on_press(State::confirm_uninstall_skill),
            ),
    );
    skills_veil("skill-uninstall-veil", card)
}

fn tool_summary(state: &State, tool: &ExtTool) -> (String, Tone, bool, String) {
    let on = state.tool_enabled(tool);
    if !on {
        return (
            shared_word("gui.skillsTools.tools.off", "Off"),
            FAINT,
            false,
            shared_word("gui.skillsTools.configure", "Configure"),
        );
    }
    if tool.name == "web_search" || tool.name == "web_fetch" {
        let vendor = web_vendor(state, &tool.name);
        let label = web_vendor_label(&vendor).to_owned();
        if tool_blocker(state, &tool.name) == "key" {
            return (
                format!(
                    "{label} \u{b7} {}",
                    shared_word("gui.skillsTools.tools.needs_key", "Needs API key")
                ),
                CLAY,
                true,
                shared_word("gui.skillsTools.configure", "Configure"),
            );
        }
        let keyless = if tool.name == "web_search" {
            vendor == "keenable"
        } else {
            vendor == "jina" || vendor == "keenable"
        };
        let tail = shared_word(
            if keyless {
                "gui.skillsTools.tools.keyless"
            } else {
                "gui.skillsTools.tools.ready"
            },
            if keyless {
                "No API key required"
            } else {
                "Ready"
            },
        );
        return (
            dotted(&label, &tail),
            MOSS,
            false,
            shared_word("gui.skillsTools.change", "Change"),
        );
    }
    if let Some(role) = tool_role_of(&tool.name) {
        if tool_blocker(state, &tool.name) == "model" {
            return (
                shared_word("gui.skillsTools.tools.needs_model", "Needs model"),
                CLAY,
                true,
                shared_word("gui.skillsTools.configure", "Configure"),
            );
        }
        if let Some(value) = role_value(state, role) {
            return (
                value.model,
                MOSS,
                false,
                shared_word("gui.skillsTools.change", "Change"),
            );
        }
    }
    (
        shared_word("gui.skillsTools.tools.ready", "Ready"),
        MOSS,
        false,
        shared_word("gui.skillsTools.configure", "Configure"),
    )
}

fn configurable_tool_card(state: &State, tool: &ExtTool) -> El {
    let name = tool.name.clone();
    let on = state.tool_enabled(tool);
    let (summary, dot, needs, cue) = tool_summary(state, tool);
    let open_name = name.clone();
    let toggle_name = name.clone();
    let card_name = name.clone();
    let blocker = tool_blocker(state, &name).to_owned();
    let switch_on = on;
    let switch = st_switch(
        &format!("tool-switch-{name}"),
        on,
        &name,
        None,
        !state.ext_busy,
        move |s: &mut State| {
            if !switch_on && !blocker.is_empty() {
                s.open_tool_detail(&open_name);
            }
            s.toggle_tool(&toggle_name, !switch_on);
        },
    );
    let button_name = name.clone();
    let open_button = row()
        .key(format!("tool-open-{name}"))
        .role("button")
        .label(name.clone())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .on_press(move |s: &mut State| s.open_tool_detail(&button_name))
        .child(plain_mono(&tool.name, 13.5, 600.0, TEXT).truncate());
    let foot_ink = if needs { CLAY } else { MUTED };
    let foot =
        row()
            .w_full()
            .center_y()
            .justify_between()
            .gap(8.0)
            .pt(8.0)
            .border_sides([1.0, 0.0, 0.0, 0.0], color(ST_TRAY_LINE))
            .child(row().center_y().gap(7.0).child(status_dot(dot)).child(
                plain(summary, 12.0, if needs { 500.0 } else { 450.0 }, foot_ink).truncate(),
            ))
            .child(
                row()
                    .center_y()
                    .gap(3.0)
                    .child(plain(cue, 12.0, 500.0, MUTED))
                    .child(glyph(&icons::ARROW_RIGHT, 13.0, MUTED)),
            );
    col()
        .key(format!("tool-card-{}", tool.name))
        .w_full()
        .role("group")
        .label(tool.name.clone())
        .gap(9.0)
        .padding(13.0)
        .px(14.0)
        .pb(12.0)
        .radius(14.0)
        .fill(color(PAPER))
        .border_sides(
            [1.0; 4],
            if needs {
                color(CLAY).alpha(0.36)
            } else {
                color(RULE)
            },
        )
        .opacity(if on { 1.0 } else { 0.66 })
        .on_press(move |s: &mut State| s.open_tool_detail(&card_name))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(11.0)
                .child(st_tile(
                    tool_tone(&tool.name),
                    30.0,
                    tool_icon(&tool.name),
                    16.0,
                ))
                .child(col().grow(1.0).min_w(0.0).child(open_button))
                .child(switch),
        )
        .child(
            plain(tool.description.as_str(), 12.0, 450.0, MUTED)
                .w_full()
                .truncate(),
        )
        .child(foot)
}

fn standard_tool_cell(state: &State, tool: &ExtTool) -> El {
    let name = tool.name.clone();
    let on = state.tool_enabled(tool);
    let builtin = tool.builtin.unwrap_or(false);
    let dim = builtin || !on;
    let info = col()
        .grow(1.0)
        .min_w(0.0)
        .opacity(if dim { 0.48 } else { 1.0 })
        .child(plain_mono(name.as_str(), 12.5, 600.0, TEXT))
        .child(if tool.description.trim().is_empty() {
            row()
        } else {
            plain(tool.description.as_str(), 12.0, 450.0, MUTED).truncate()
        });
    let control = if builtin {
        st_fixed_switch(&format!("tool-toggle-{name}"), on, &name)
    } else {
        let open_name = name.clone();
        let toggle_name = name.clone();
        let blocker = tool_blocker(state, &name).to_owned();
        st_switch(
            &format!("tool-toggle-{name}"),
            on,
            &name,
            None,
            !state.ext_busy,
            move |s: &mut State| {
                if !on && !blocker.is_empty() {
                    s.open_tool_detail(&open_name);
                }
                s.toggle_tool(&toggle_name, !on);
            },
        )
    };
    row()
        .key(format!("tool-row-{name}"))
        .grow(1.0)
        .min_w(0.0)
        .center_y()
        .justify_between()
        .gap(14.0)
        .padding(11.0)
        .px(16.0)
        .fill(color(PAPER))
        .child(info)
        .child(control)
}

fn tool_group_chip(key: &str, label_text: &str, count: &str, selected: bool, group: &str) -> El {
    let group = group.to_owned();
    row()
        .key(key)
        .role("button")
        .label(spaced(&label_text, count))
        .checked(selected)
        .focusable(true)
        .h(27.0)
        .px(9.0)
        .gap(5.0)
        .center()
        .radius(7.0)
        .fill(if selected {
            color(SEG_ON)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(if selected { SEG_ON } else { WASH }))
        .border_sides(
            [1.0; 4],
            if selected {
                color(FOCUS_WARM)
            } else {
                Color::TRANSPARENT
            },
        )
        .child(plain(
            label_text,
            12.5,
            if selected { 600.0 } else { 450.0 },
            if selected { TEXT } else { MUTED },
        ))
        .child(mono_label(count, 11.0, 500.0, FAINT))
        .on_press(move |s: &mut State| s.set_tool_group(&group))
}

fn tools_list(state: &State, width: f32, viewport_width: f32) -> El {
    let visible: Vec<&ExtTool> = state
        .ext_tools
        .iter()
        .filter(|tool| tool.mcp_server.is_none())
        .collect();
    let find = |name: &str| visible.iter().find(|tool| tool.name == name).copied();
    let known = |name: &str| find(name);
    let featured: Vec<&ExtTool> = CONFIGURABLE_TOOLS
        .iter()
        .filter_map(|id| known(id))
        .filter(|tool| !tool.builtin.unwrap_or(false))
        .collect();
    let mut on_count = 0usize;
    let mut total_count = 0usize;
    for (_, ids) in TOOL_GROUPS {
        for id in ids {
            let Some(tool) = known(id) else { continue };
            if tool.builtin.unwrap_or(false) {
                continue;
            }
            total_count += 1;
            if state.tool_enabled(tool) && tool_blocker(state, id).is_empty() {
                on_count += 1;
            }
        }
    }
    let counter_text = shared_fill(
        "gui.skillsTools.tools.counter",
        "On {on} / {total}",
        &[
            ("on", &on_count.to_string()),
            ("total", &total_count.to_string()),
        ],
    );
    let group_rows: Vec<(&str, Vec<&ExtTool>)> = TOOL_GROUPS
        .iter()
        .map(|(group, ids)| {
            let rows: Vec<&ExtTool> = ids
                .iter()
                .filter(|id| !CONFIGURABLE_TOOLS.contains(id))
                .filter_map(|id| known(id))
                .collect();
            (*group, rows)
        })
        .filter(|(_, rows)| !rows.is_empty())
        .collect();
    let all_standard: Vec<&ExtTool> = group_rows
        .iter()
        .flat_map(|(_, rows)| rows.iter().copied())
        .collect();
    let active_group = if state.tool_group == "all"
        || group_rows
            .iter()
            .any(|(group, _)| *group == state.tool_group)
    {
        state.tool_group.as_str()
    } else {
        "all"
    };
    let query = state.tool_search.text.trim().to_lowercase();
    let visible_standard: Vec<&ExtTool> = if active_group == "all" {
        all_standard.clone()
    } else {
        group_rows
            .iter()
            .find(|(group, _)| *group == active_group)
            .map(|(_, rows)| rows.clone())
            .unwrap_or_default()
    }
    .into_iter()
    .filter(|tool| {
        query.is_empty()
            || tool.name.to_lowercase().contains(&query)
            || tool.description.to_lowercase().contains(&query)
    })
    .collect();
    let mut page = col()
        .key("tools-pane")
        .w_full()
        .gap(18.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .flex_wrap()
                .child(
                    col()
                        .grow(1.0)
                        .min_w(200.0)
                        .gap(4.0)
                        .child(st_eyebrow(
                            &shared_word(
                                "gui.skillsTools.tools.featured_title",
                                "Configurable tools",
                            ),
                            Some(&featured.len().to_string()),
                            false,
                        ))
                        .child(plain(
                            shared_word(
                                "gui.skillsTools.tools.featured_sub",
                                "Click a card to configure API keys, search vendors, or assigned media models.",
                            ),
                            12.5,
                            450.0,
                            MUTED,
                        )),
                )
                .child(mono_label(counter_text.as_str(), 12.5, 600.0, MUTED)),
        );
    if !featured.is_empty() {
        let cols = if viewport_width > 1020.0 {
            3
        } else if viewport_width > 640.0 {
            2
        } else {
            1
        };
        let gap = 12.0;
        let cell_w = ((width - gap * (cols - 1) as f32) / cols as f32).max(180.0);
        let cards: Vec<El> = featured
            .iter()
            .map(|tool| configurable_tool_card(state, tool))
            .collect();
        page = page.child(
            col()
                .key("tool-featured")
                .w_full()
                .gap(12.0)
                .child(card_grid(cards, cols, cell_w, gap)),
        );
    }
    let mut chips = row()
        .key("tool-groups")
        .role("group")
        .label(shared_word(
            "gui.skillsTools.tools.matrix_title",
            "All tools",
        ))
        .gap(4.0)
        .flex_wrap()
        .child(tool_group_chip(
            "tool-group-all",
            &shared_word("gui.skillsTools.tools.filter_all", "All"),
            &all_standard.len().to_string(),
            active_group == "all",
            "all",
        ));
    for (group, rows) in &group_rows {
        chips = chips.child(tool_group_chip(
            &format!("tool-group-{group}"),
            &shared_word(tool_group_title(group), group),
            &rows.len().to_string(),
            active_group == *group,
            group,
        ));
    }
    let head = row()
        .key("tool-matrix-head")
        .w_full()
        .center_y()
        .justify_between()
        .gap(12.0)
        .flex_wrap()
        .padding(11.0)
        .px(15.0)
        .fill(color(ST_TRAY))
        .border_sides([0.0, 0.0, 1.0, 0.0], color(ST_TRAY_LINE))
        .child(chips)
        .child(st_search_box(
            &state.tool_search,
            "tool-search",
            &shared_word("gui.skillsTools.tools.search", "Search tools"),
            200.0,
            28.0,
            true,
            |s: &mut State| &mut s.tool_search,
        ));
    let mut matrix = col()
        .key("tool-matrix")
        .w_full()
        .radius(15.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .shadow(1.0, 2.0, color(RING_2))
        .child(head);
    if visible_standard.is_empty() {
        matrix = matrix.child(
            plain(
                shared_word("gui.skillsTools.tools.none", "No matching tool"),
                13.0,
                450.0,
                FAINT,
            )
            .w_full()
            .py(24.0)
            .px(16.0)
            .center(),
        );
    } else {
        let cols = if viewport_width > 780.0 { 2 } else { 1 };
        let mut grid = col().w_full().gap(1.0).fill(color(ST_TRAY_LINE));
        for chunk in visible_standard.chunks(cols) {
            let mut line = row().w_full().gap(1.0).fill(color(ST_TRAY_LINE));
            for tool in chunk {
                line = line.child(standard_tool_cell(state, tool));
            }
            if chunk.len() < cols {
                for _ in chunk.len()..cols {
                    line = line.child(el().grow(1.0).min_w(0.0).fill(color(ST_TRAY_LINE)));
                }
            }
            grid = grid.child(line);
        }
        matrix = matrix.child(grid);
    }
    let mut matrix_head = row().w_full().center_y().gap(8.0);
    matrix_head = matrix_head.child(st_eyebrow(
        &shared_word("gui.skillsTools.tools.matrix_title", "All tools"),
        Some(&all_standard.len().to_string()),
        true,
    ));
    if featured.is_empty() {
        matrix_head = matrix_head.child(mono_label(counter_text.as_str(), 12.0, 600.0, MUTED));
    }
    page.child(matrix_head).child(matrix)
}

fn tool_picture_callout(state: &State, vendor: &str) -> Option<El> {
    let picture = state.picture_search.as_ref()?;
    if picture.ready && !picture.fallback {
        return None;
    }
    let (message, bad) = if picture.ready {
        let name = web_vendor_label(&picture.vendor).to_owned();
        (
            shared_fill(
                "gui.skillsTools.tools.ppt_image_fallback",
                "Deck generation cannot use this search API's pictures. It will use {name} instead.",
                &[("name", &name)],
            ),
            false,
        )
    } else if !web_vendor_serves_pictures(vendor) {
        (
            shared_word(
                "gui.skillsTools.tools.ppt_image_missing",
                "Deck generation cannot use this search API's pictures and no Serper key is configured, so it cannot run.",
            ),
            true,
        )
    } else {
        let name = web_vendor_label(vendor).to_owned();
        let (key, fallback) = if vendor == "serper" {
            (
                "gui.skillsTools.tools.ppt_image_no_key",
                "Deck generation has no picture search key it can use. Set the {name} key here to enable it.",
            )
        } else {
            (
                "gui.skillsTools.tools.ppt_image_no_key_or_serper",
                "Deck generation has no picture search key it can use. Set the {name} key here, or a Serper key, to enable it.",
            )
        };
        (shared_fill(key, fallback, &[("name", &name)]), true)
    };
    Some(st_callout("tool-picture-callout", message.as_str(), bad))
}

fn tool_web_fields(state: &State, tool_name: &str) -> El {
    let vendor = web_vendor(state, tool_name);
    let vendor_label = web_vendor_label(&vendor).to_owned();
    let field_label = shared_word(
        if tool_name == "web_search" {
            "gui.skillsTools.tools.search_vendor"
        } else {
            "gui.skillsTools.tools.fetch_vendor"
        },
        if tool_name == "web_search" {
            "Search service"
        } else {
            "Fetch service"
        },
    );
    let current_label = web_vendor_label(&vendor).to_owned();
    let mut fields = col().key("tool-web-fields").w_full().gap(15.0);
    let mut vendor_control = col()
        .gap(7.0)
        .child(plain(field_label.clone(), 12.5, 600.0, TEXT));
    let select = row()
        .key("tool-web-vendor")
        .role("combobox")
        .label(comma_sep(&field_label, &current_label))
        .has_popup(HasPopup::Listbox)
        .expanded(state.web_vendor_menu_open)
        .focusable(!state.ext_busy)
        .disabled(state.ext_busy)
        .w_full()
        .h(36.0)
        .px(12.0)
        .gap(8.0)
        .center_y()
        .radius(8.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(SURFACE))
        .child(plain(current_label, 13.0, 450.0, TEXT).grow(1.0).min_w(0.0))
        .child(glyph(&icons::CHEVRON_DOWN, 12.0, FAINT))
        .on_press(|s: &mut State| {
            s.web_vendor_menu_open = !s.web_vendor_menu_open;
        });
    vendor_control = vendor_control.child(select);
    if state.web_vendor_menu_open {
        let mut list = col()
            .key("tool-vendor-list")
            .role("listbox")
            .label(field_label)
            .w_full()
            .padding(5.0)
            .gap(2.0)
            .radius(8.0)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .box_shadow(popover_shadow(light_mode()));
        for choice in web_vendor_choices(tool_name) {
            let chosen = *choice == vendor;
            let pick = (*choice).to_owned();
            let tool_owned = tool_name.to_owned();
            let label_text = web_vendor_label(choice).to_owned();
            list = list.child(
                row()
                    .key(format!("tool-vendor-{choice}"))
                    .role("option")
                    .label(label_text.clone())
                    .checked(chosen)
                    .focusable(!state.ext_busy)
                    .disabled(state.ext_busy)
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .px(8.0)
                    .py(5.0)
                    .radius(6.0)
                    .fill(if chosen {
                        color(ST_TRAY)
                    } else {
                        Color::TRANSPARENT
                    })
                    .hover_fill(color(SURFACE))
                    .child(el().size(6.0, 6.0).radius(3.0).fill(color(if chosen {
                        GOLD
                    } else {
                        RULE
                    })))
                    .child(plain(
                        label_text,
                        12.5,
                        if chosen { 600.0 } else { 450.0 },
                        if chosen { TEXT } else { MUTED },
                    ))
                    .on_press(move |s: &mut State| {
                        s.submit_web_vendor(&tool_owned, &pick);
                        s.web_vendor_menu_open = false;
                    }),
            );
        }
        vendor_control = vendor_control.child(list);
    }
    fields = fields.child(vendor_control);
    if tool_name == "web_search"
        && let Some(callout) = tool_picture_callout(state, &vendor)
    {
        fields = fields.child(callout);
    }
    let key_label = shared_fill(
        "gui.skillsTools.tools.vendor_key",
        "{name} API key",
        &[("name", &vendor_label)],
    );
    let has_key = web_key_on_file(state, tool_name);
    let vendor_url = web_vendor_url(&vendor).map(str::to_owned);
    let get_key = shared_word("gui.skillsTools.get_key", "Get API key");
    let mut key_head = row()
        .w_full()
        .center_y()
        .justify_between()
        .gap(10.0)
        .child(plain(key_label.clone(), 12.5, 600.0, TEXT));
    if let Some(url) = vendor_url {
        key_head = key_head.child(
            row()
                .key("tool-web-key-help")
                .role("button")
                .label(get_key.clone())
                .focusable(true)
                .gap(4.0)
                .center_y()
                .px(4.0)
                .py(1.0)
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(plain(get_key, 12.0, 500.0, AMBER))
                .child(glyph(&icons::LINK_SQUARE, 12.0, AMBER))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.open_link(&url, tx);
                }),
        );
    }
    let placeholder = shared_word(
        if has_key {
            "gui.skillsTools.key_set_ph"
        } else {
            "gui.skillsTools.key_ph"
        },
        if has_key {
            "Saved - paste to replace"
        } else {
            "Paste API key"
        },
    );
    let submit_tool = tool_name.to_owned();
    let save_tool = tool_name.to_owned();
    let clear_tool = tool_name.to_owned();
    let mut input_row = row().w_full().center_y().gap(8.0).child(
        text_input(
            &state.web_key_input,
            TextStyle::new(13.0, 450.0).mono().lh(18.0),
        )
        .key("tool-web-key-input")
        .label(key_label)
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .px(10.0)
        .radius(8.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .placeholder(placeholder, color(FAINT))
        .on_edit(|s: &mut State| &mut s.web_key_input)
        .on_submit(move |s: &mut State, _| s.submit_web_key(&submit_tool, false)),
    );
    if state.ext_busy {
        input_row = input_row.child(st_button(
            "tool-web-key-save",
            &shared_word("gui.set.checking", "Checking..."),
            StButtonStyle::Primary,
            false,
            false,
            None,
        ));
    } else {
        input_row = input_row.child(
            st_button(
                "tool-web-key-save",
                &if has_key {
                    shared_word("gui.skillsTools.update", "Update")
                } else {
                    shared_word("gui.save", "Save")
                },
                StButtonStyle::Primary,
                false,
                true,
                None,
            )
            .on_press(move |s: &mut State| s.submit_web_key(&save_tool, false)),
        );
        if has_key {
            input_row = input_row.child(
                st_button(
                    "tool-web-key-clear",
                    &shared_word("gui.skillsTools.clear", "Clear"),
                    StButtonStyle::Ghost,
                    false,
                    true,
                    None,
                )
                .on_press(move |s: &mut State| s.submit_web_key(&clear_tool, true)),
            );
        }
    }
    fields = fields.child(col().w_full().gap(7.0).child(key_head).child(input_row));
    if !has_key && !web_borrowed_key(&state.settings_raw, &vendor).is_empty() {
        fields = fields.child(plain(
            shared_fill(
                "gui.skillsTools.tools.borrowed_key",
                "{name} API key is already set.",
                &[("name", &vendor_label)],
            ),
            12.5,
            450.0,
            MUTED,
        ));
    }
    fields
}

fn tool_role_field(state: &State, role: &str) -> El {
    let value = role_value(state, role);
    let mut field = col()
        .key("tool-role-field")
        .w_full()
        .gap(7.0)
        .child(plain(
            shared_word("gui.skillsTools.tools.model", "Model"),
            12.5,
            600.0,
            TEXT,
        ))
        .child(role_control_in(state, role, value.as_ref(), true));
    if state.role_picker.as_deref() == Some(role) {
        field = field.child(role_picker(state, role));
    }
    field
}

fn tool_detail_modal(state: &State, layout: Layout) -> Option<El> {
    if !state.tool_detail_open {
        return None;
    }
    let name = state.tool_detail_name.clone();
    let tool = state.ext_tools.iter().find(|tool| tool.name == name);
    let on = tool.is_some_and(|tool| state.tool_enabled(tool));
    let blocker = if on { tool_blocker(state, &name) } else { "" };
    let (status_word, status_ink) = if !on {
        (shared_word("gui.skillsTools.tools.off", "Off"), FAINT)
    } else if blocker == "key" {
        (
            shared_word("gui.skillsTools.tools.needs_key", "Needs API key"),
            CLAY,
        )
    } else if blocker == "model" {
        (
            shared_word("gui.skillsTools.tools.needs_model", "Needs model"),
            CLAY,
        )
    } else {
        (shared_word("gui.skillsTools.tools.ready", "Ready"), MOSS)
    };
    let builtin = tool.is_some_and(|tool| tool.builtin.unwrap_or(false));
    let mut controls = row().gap(8.0).center_y();
    if tool.is_some() {
        if builtin {
            controls = controls.child(st_fixed_switch("tool-detail-switch", on, &name));
        } else {
            let toggle_name = name.clone();
            controls = controls.child(st_switch(
                "tool-detail-switch",
                on,
                &name,
                None,
                !state.ext_busy,
                move |s: &mut State| {
                    let current = s
                        .ext_tools
                        .iter()
                        .find(|tool| tool.name == toggle_name)
                        .is_some_and(|tool| s.tool_enabled(tool));
                    s.toggle_tool(&toggle_name, !current);
                },
            ));
        }
    }
    controls = controls.child(
        st_icon_button(
            "tool-detail-close",
            &icons::CLOSE,
            &shared_word("gui.close", "Close"),
            true,
        )
        .on_press(State::close_tool_detail),
    );
    let head = row()
        .w_full()
        .center_y()
        .gap(13.0)
        .padding(18.0)
        .px(22.0)
        .pb(16.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(st_tile(tool_tone(&name), 42.0, tool_icon(&name), 20.0))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(
                    plain_mono(name.as_str(), 16.0, 600.0, TEXT)
                        .key("tool-detail-name")
                        .truncate(),
                )
                .child(
                    row()
                        .key("tool-detail-tags")
                        .gap(6.0)
                        .center_y()
                        .flex_wrap()
                        .child(
                            row()
                                .key("tool-detail-status")
                                .gap(7.0)
                                .center_y()
                                .child(status_dot(status_ink))
                                .child(plain(status_word, 12.5, 500.0, status_ink)),
                        ),
                ),
        )
        .child(controls);
    let mut content = col().w_full().gap(15.0).padding(18.0).px(22.0).pb(22.0);

    if let Some(tool) = tool {
        if !tool.description.is_empty() {
            content =
                content.child(plain(tool.description.as_str(), 13.0, 450.0, MUTED).wrap_anywhere());
        }
        if name == "web_search" || name == "web_fetch" {
            content = content.child(tool_web_fields(state, &name));
        } else if let Some(role) = tool_role_of(&name) {
            content = content.child(tool_role_field(state, role));
        }
        if let Some(status) = &state.ext_status {
            content = content.child(plain(status.as_str(), 11.5, 450.0, MUTED));
        }
    } else {
        content = content.child(plain(
            crate::i18n::localize("This tool is not configured.".into()),
            13.0,
            500.0,
            MUTED,
        ));
    }
    if let Some(error) = &state.error {
        content = content.child(st_inline_err("tool-detail-error", error.as_str()));
    }
    let body = col()
        .key("tool-detail-body")
        .w_full()
        .max_h(dialog_body_max(layout))
        .scroll(ScrollSpec::default())
        .child(content)
        .scroll_bar_styled(overlay_bar());
    let footer = row()
        .w_full()
        .center_y()
        .gap(10.0)
        .padding(12.0)
        .px(22.0)
        .fill(color(ST_TRAY))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
        .child(el().grow(1.0))
        .child(
            st_button(
                "tool-detail-done",
                &shared_word("gui.skillsTools.done", "Done"),
                StButtonStyle::Normal,
                false,
                true,
                None,
            )
            .on_press(State::close_tool_detail),
        );
    let card = skills_dialog_card("tool-detail-page", &name, layout, 560.0, |s: &mut State| {
        s.close_tool_detail()
    })
    .child(head)
    .child(body)
    .child(footer);
    Some(skills_veil("tool-detail-veil", card))
}
fn mcp_status_view(server: &McpServer, busy: bool) -> (String, Tone, &'static str, bool, String) {
    let kind = mcp_chip(server, busy);
    match kind {
        "connected" => (
            shared_word("gui.skillsTools.mcp.connected", "Connected"),
            MOSS,
            "neutral",
            false,
            shared_word("gui.skillsTools.configure", "Configure"),
        ),
        "connecting" => (
            shared_word("gui.skillsTools.mcp.connecting", "Connecting"),
            GOLD,
            "warn",
            true,
            shared_word("gui.skillsTools.details", "Details"),
        ),
        "setup" => (
            shared_word("gui.skillsTools.mcp.setup", "Needs setup"),
            GOLD,
            "warn",
            false,
            shared_word("gui.skillsTools.configure", "Configure"),
        ),
        "failed" => (
            shared_word("gui.skillsTools.mcp.failed", "Connection failed"),
            CLAY,
            "bad",
            false,
            shared_word("gui.skillsTools.configure", "Configure"),
        ),
        _ => (
            shared_word("gui.skillsTools.mcp.off", "Off"),
            FAINT,
            "neutral",
            false,
            shared_word("gui.skillsTools.configure", "Configure"),
        ),
    }
}

fn mcp_card(state: &State, server: &McpServer) -> El {
    let name = server.name.clone();
    let card_name = name.clone();
    let enabled = server.enabled;
    let busy = state.ext_busy;
    let kind = mcp_chip(server, busy);
    let (label_text, dot, tray_tone, spinning, cue) = mcp_status_view(server, busy);
    let open_name = name.clone();
    let open_title = row()
        .key(format!("mcp-open-{name}"))
        .role("button")
        .label(name.clone())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .on_press(move |s: &mut State| s.open_mcp_detail(&open_name))
        .child(plain_mono(name.as_str(), 13.5, 600.0, TEXT).truncate());
    let mut tags = row().gap(5.0).center_y().flex_wrap();
    if !server.transport.is_empty() {
        tags = tags.child(st_pill(server.transport.to_uppercase(), PillTone::Mono));
    }
    tags = tags.child(st_pill(
        shared_fill(
            "gui.skillsTools.mcp.tools_n",
            "{n} tools",
            &[("n", &server.tool_count.to_string())],
        ),
        PillTone::Neutral,
    ));
    let needs_cred = mcp_needs_credential(server);
    let toggle_name = name.clone();
    let toggle = st_switch(
        &format!("mcp-toggle-{name}"),
        enabled,
        &name,
        None,
        !state.ext_busy,
        move |s: &mut State| {
            if !enabled && needs_cred {
                s.open_mcp_detail(&toggle_name);
            }
            let target = toggle_name.clone();
            s.toggle_mcp(&target, !enabled);
        },
    );
    let mut body = col()
        .w_full()
        .padding(15.0)
        .px(16.0)
        .pb(13.0)
        .gap(10.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(11.0)
                .child(st_tile(mcp_tone(&name), 30.0, &icons::PLUG, 15.0))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(3.0)
                        .child(open_title)
                        .child(tags),
                )
                .child(toggle),
        );
    if enabled
        && kind == "failed"
        && let Some(error) = server.error.as_deref().filter(|error| !error.is_empty())
    {
        body = body.child(
            plain_mono(error.to_owned(), 11.5, 450.0, CLAY)
                .w_full()
                .truncate()
                .help(error.to_owned()),
        );
    }
    let (tray_bg, tray_line, foot_ink) = match tray_tone {
        "bad" => (ST_BAD_BG, ST_BAD_LINE, CLAY),
        "warn" => (ST_WARN_BG, ST_WARN_LINE, GOLD),
        _ => (ST_TRAY, ST_TRAY_LINE, FAINT),
    };
    let foot = row()
        .w_full()
        .center_y()
        .justify_between()
        .gap(10.0)
        .padding(9.0)
        .px(16.0)
        .fill(color(tray_bg))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(tray_line))
        .child(
            row()
                .center_y()
                .gap(7.0)
                .child(if spinning {
                    spinner(11.0, GOLD)
                } else {
                    status_dot(dot)
                })
                .child(plain(
                    label_text,
                    12.0,
                    if tray_tone == "neutral" { 450.0 } else { 500.0 },
                    foot_ink,
                )),
        )
        .child(
            row()
                .center_y()
                .gap(3.0)
                .child(plain(cue, 12.0, 500.0, MUTED))
                .child(glyph(&icons::ARROW_RIGHT, 13.0, MUTED)),
        );
    col()
        .key(format!("mcp-card-{name}"))
        .w_full()
        .role("group")
        .label(name)
        .radius(15.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .shadow(1.0, 2.0, color(RING_2))
        .opacity(if enabled { 1.0 } else { 0.66 })
        .child(body)
        .child(foot)
        .on_press(move |s: &mut State| s.open_mcp_detail(&card_name))
}

fn mcp_list(state: &State, width: f32) -> El {
    let rows = &state.ext_mcp;
    let connected = rows
        .iter()
        .filter(|server| mcp_chip(server, state.ext_busy) == "connected")
        .count();
    let path = config_path_label(state);
    let prompt = shared_word(
        "gui.skillsTools.mcp.add_prompt",
        "Help me connect an MCP server. My requirements are as follows:",
    );
    let add_button = |key: &str| {
        let prompt = prompt.clone();
        st_button(
            key,
            &shared_word("gui.skillsTools.mcp.add", "Add MCP server"),
            StButtonStyle::Primary,
            false,
            true,
            Some(&icons::PLUS),
        )
        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
            s.add_chat_prompt(&prompt);
            tx.focus("composer", true);
        })
    };
    let mut meta = row().gap(10.0).center_y().flex_wrap().grow(1.0).min_w(0.0);
    if !rows.is_empty() {
        meta = meta.child(mono_label(
            shared_fill(
                "gui.skillsTools.mcp.counter",
                "Connected {on} / {total}",
                &[
                    ("on", &connected.to_string()),
                    ("total", &rows.len().to_string()),
                ],
            ),
            12.5,
            600.0,
            MUTED,
        ));
    }
    meta = meta.child(
        plain(
            shared_fill(
                "gui.skillsTools.mcp.add_hint",
                "A server the catalogue does not list goes into tools.mcpServers in {path} by hand.",
                &[("path", &path)],
            ),
            12.5,
            450.0,
            FAINT,
        )
        .wrap_anywhere(),
    );
    let mut page = col().key("mcp-pane").w_full().gap(14.0).child(
        row()
            .key("mcp-toolbar")
            .w_full()
            .center_y()
            .gap(10.0)
            .flex_wrap()
            .child(meta)
            .child(add_button("mcp-add")),
    );
    if rows.is_empty() {
        page = page.child(st_empty_box(
            "mcp-empty",
            &icons::PLUG,
            Some(&shared_word(
                "gui.skillsTools.mcp.none",
                "No MCP server configured",
            )),
            Some(&shared_word(
                "gui.skillsTools.mcp.none_sub",
                "An MCP server hands Raven tools and data from outside.",
            )),
            Some(add_button("mcp-add-empty")),
        ));
    } else {
        let (cols, cell_w) = grid_columns(width, 280.0, 14.0);
        let cards: Vec<El> = rows.iter().map(|server| mcp_card(state, server)).collect();
        page = page.child(card_grid(cards, cols, cell_w, 14.0));
    }
    page
}

fn mcp_needs_credential(server: &McpServer) -> bool {
    server.auth.as_deref().is_some_and(|auth| auth != "none")
        && !server.credentialed.unwrap_or(false)
}

fn mcp_field_card(
    state: &State,
    name: &str,
    index: usize,
    field: &crate::app::McpAuthField,
    credentialed: bool,
) -> El {
    let key = field.key.clone();
    let field_label = if field.label.is_empty() {
        shared_word("gui.skillsTools.mcp.api_key", "API key")
    } else {
        field.label.clone()
    };
    let placeholder = shared_word(
        if credentialed {
            "gui.skillsTools.key_set_ph"
        } else {
            "gui.skillsTools.key_ph"
        },
        if credentialed {
            "Saved - paste to replace"
        } else {
            "Paste API key"
        },
    );
    let get_key = shared_word("gui.skillsTools.get_key", "Get API key");
    let mut heading = row()
        .w_full()
        .center_y()
        .justify_between()
        .gap(10.0)
        .child(plain(field_label.clone(), 12.5, 600.0, TEXT));
    if let Some(url) = field.help_url.clone() {
        heading = heading.child(
            row()
                .key(format!("mcp-field-help-{key}"))
                .role("button")
                .label(get_key.clone())
                .focusable(true)
                .gap(4.0)
                .center_y()
                .px(4.0)
                .py(1.0)
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(plain(get_key, 12.0, 500.0, AMBER))
                .child(glyph(&icons::LINK_SQUARE, 12.0, AMBER))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.open_link(&url, tx);
                }),
        );
    }
    let mut input_row = row().w_full().gap(8.0).center_y();
    if let Some(edit) = state.mcp_field_inputs.get(index) {
        let input_key = key.clone();
        input_row = input_row.child(
            text_input(edit, TextStyle::new(13.0, 450.0).mono().lh(18.0))
                .key(format!("mcp-field-input-{input_key}"))
                .label(field_label)
                .grow(1.0)
                .min_w(0.0)
                .h(32.0)
                .px(10.0)
                .radius(8.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .color(color(TEXT))
                .placeholder(placeholder, color(FAINT))
                .on_edit(move |s: &mut State| &mut s.mcp_field_inputs[index]),
        );
    }
    let save_name = name.to_owned();
    let clear_name = name.to_owned();
    let save_key = key.clone();
    let clear_key = key.clone();
    if state.ext_busy {
        input_row = input_row.child(st_button(
            &format!("mcp-field-save-{save_key}"),
            &shared_word("gui.set.checking", "Checking..."),
            StButtonStyle::Primary,
            false,
            false,
            None,
        ));
    } else {
        input_row = input_row.child(
            st_button(
                &format!("mcp-field-save-{save_key}"),
                &if credentialed {
                    shared_word("gui.skillsTools.update", "Update")
                } else {
                    shared_word("gui.save", "Save")
                },
                StButtonStyle::Primary,
                false,
                true,
                None,
            )
            .on_press(move |s: &mut State| s.submit_mcp_field(&save_name, index, false)),
        );
        if credentialed {
            input_row = input_row.child(
                st_button(
                    &format!("mcp-field-clear-{clear_key}"),
                    &shared_word("gui.skillsTools.clear", "Clear"),
                    StButtonStyle::Ghost,
                    false,
                    true,
                    None,
                )
                .on_press(move |s: &mut State| s.submit_mcp_field(&clear_name, index, true)),
            );
        }
    }
    col()
        .key(format!("mcp-field-{key}"))
        .w_full()
        .gap(7.0)
        .child(heading)
        .child(input_row)
}

fn mcp_detail_modal(state: &State, layout: Layout) -> Option<El> {
    if !state.mcp_detail_open {
        return None;
    }
    let name = state.mcp_detail_name.clone();
    let server = state.ext_mcp.iter().find(|server| server.name == name);
    let Some(server) = server else {
        let card = skills_dialog_card("mcp-detail-page", &name, layout, 560.0, |s: &mut State| {
            s.close_mcp_detail()
        })
        .padding(18.0)
        .gap(12.0)
        .child(plain(
            crate::i18n::localize("This server is not configured.".into()),
            13.0,
            500.0,
            MUTED,
        ));
        return Some(skills_veil("mcp-detail-veil", card));
    };
    let busy = state.ext_busy;
    let kind = mcp_chip(server, busy);
    let (status_label, _status_ink, _tray, _spin, _cue) = mcp_status_view(server, busy);
    let sub_tone = match kind {
        "connected" => MOSS,
        "failed" => CLAY,
        "setup" | "connecting" => GOLD,
        _ => FAINT,
    };
    let enabled = server.enabled;
    let toggle = st_switch(
        "mcp-detail-switch",
        enabled,
        &name,
        None,
        !state.ext_busy,
        {
            let target = name.clone();
            move |s: &mut State| {
                let current = s
                    .ext_mcp
                    .iter()
                    .find(|server| server.name == target)
                    .is_some_and(|server| server.enabled);
                s.toggle_mcp(&target, !current);
            }
        },
    );
    let mut tags = row().key("mcp-detail-tags").gap(6.0).center_y().flex_wrap();
    if !server.transport.is_empty() {
        tags = tags.child(st_pill(server.transport.to_uppercase(), PillTone::Mono));
    }
    let head = row()
        .w_full()
        .center_y()
        .gap(13.0)
        .padding(18.0)
        .px(22.0)
        .pb(16.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(st_tile(mcp_tone(&server.name), 42.0, &icons::PLUG, 20.0))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(
                    plain_mono(server.name.as_str(), 16.0, 600.0, TEXT)
                        .key("mcp-detail-name")
                        .truncate(),
                )
                .child(
                    row()
                        .key("mcp-detail-status")
                        .gap(7.0)
                        .center_y()
                        .flex_wrap()
                        .child(if kind == "connecting" {
                            spinner(11.0, GOLD)
                        } else {
                            status_dot(sub_tone)
                        })
                        .child(plain(status_label, 12.5, 500.0, sub_tone))
                        .child(tags),
                ),
        )
        .child(
            row().gap(8.0).center_y().child(toggle).child(
                st_icon_button(
                    "mcp-detail-close",
                    &icons::CLOSE,
                    &shared_word("gui.close", "Close"),
                    true,
                )
                .on_press(State::close_mcp_detail),
            ),
        );
    let mut content = col().w_full().gap(14.0).padding(18.0).px(22.0).pb(22.0);

    let detail = state.mcp_detail.as_ref();
    if detail.is_none() {
        let wait = col()
            .key("mcp-detail-wait")
            .gap(10.0)
            .role("status")
            .label(shared_word("gui.skillsTools.loading", "Loading..."))
            .child(st_wait_bar(200.0, 12.0))
            .child(st_wait_bar(360.0, 36.0));
        content = content.child(wait);
    } else if let Some(detail) = detail {
        let failed = kind == "failed" || server.state == "error" || server.state == "auth_required";
        if failed || (busy && server.error.is_some()) {
            let retry_label = shared_word(
                if busy {
                    "gui.skillsTools.mcp.connecting"
                } else {
                    "gui.skillsTools.mcp.retry"
                },
                if busy { "Connecting" } else { "Reconnect" },
            );
            let retry_name = name.clone();
            let err_text = server
                .error
                .clone()
                .filter(|error| !error.is_empty())
                .unwrap_or_else(|| shared_word("gui.skillsTools.mcp.failed", "Connection failed"));
            let retry = st_button(
                "mcp-detail-retry",
                &retry_label,
                StButtonStyle::Normal,
                false,
                !busy,
                None,
            );
            let retry = if busy {
                retry
            } else {
                retry.on_press(move |s: &mut State| s.retry_mcp(&retry_name))
            };
            content = content.child(
                row()
                    .key("mcp-detail-error")
                    .w_full()
                    .items_start()
                    .gap(12.0)
                    .padding(11.0)
                    .px(13.0)
                    .radius(10.0)
                    .fill(color(ST_BAD_BG))
                    .border_sides([1.0; 4], color(ST_BAD_LINE))
                    .child(
                        plain_mono(err_text, 12.0, 450.0, CLAY)
                            .grow(1.0)
                            .min_w(0.0)
                            .wrap_anywhere(),
                    )
                    .child(retry),
            );
        }
        let auth = server.auth.as_deref().unwrap_or("none");
        if auth == "oauth" {
            let credentialed = server.credentialed.unwrap_or(false);
            let mut auth_row = row()
                .key("mcp-detail-auth-row")
                .w_full()
                .center_y()
                .gap(8.0)
                .flex_wrap();
            if credentialed {
                let name_reauth = name.clone();
                let name_revoke = name.clone();
                auth_row = auth_row
                    .child(st_pill(
                        shared_word("gui.skillsTools.mcp.authorized", "Authorized"),
                        PillTone::Ok,
                    ))
                    .child(
                        st_button(
                            "mcp-detail-reauth",
                            &shared_word("gui.skillsTools.mcp.reauth", "Re-authorize"),
                            StButtonStyle::Ghost,
                            false,
                            true,
                            None,
                        )
                        .on_press(move |s: &mut State| s.sign_in_mcp(&name_reauth)),
                    )
                    .child(
                        st_button(
                            "mcp-detail-revoke",
                            &shared_word("gui.skillsTools.mcp.revoke", "Revoke"),
                            StButtonStyle::Ghost,
                            false,
                            true,
                            None,
                        )
                        .on_press(move |s: &mut State| s.revoke_mcp_auth(&name_revoke)),
                    );
            } else {
                let auth_name = name.clone();
                auth_row = auth_row.child(
                    st_button(
                        "mcp-detail-auth",
                        &shared_word("gui.skillsTools.mcp.auth_browser", "Authorize in browser"),
                        StButtonStyle::Primary,
                        false,
                        true,
                        None,
                    )
                    .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                        s.open_mcp_auth(&auth_name, tx);
                    }),
                );
            }
            content = content.child(auth_row);
        } else if auth == "none" || auth.is_empty() {
            content = content.child(plain(
                shared_word(
                    "gui.skillsTools.mcp.no_credential",
                    "This server takes no credential",
                ),
                12.5,
                450.0,
                MUTED,
            ));
        } else if detail.fields.is_empty() {
            let note = if detail.known {
                shared_word(
                    "gui.skillsTools.mcp.no_credential",
                    "This server takes no credential",
                )
            } else {
                shared_word(
                    "gui.skillsTools.mcp.no_fields",
                    "The catalogue names no credential field for this server",
                )
            };
            content = content.child(plain(note, 12.5, 450.0, MUTED).wrap_anywhere());
        } else {
            for (index, field) in detail.fields.iter().enumerate() {
                content = content.child(mcp_field_card(
                    state,
                    &name,
                    index,
                    field,
                    server.credentialed.unwrap_or(false),
                ));
            }
        }
        let mut facts = col()
            .key("mcp-detail-facts")
            .w_full()
            .gap(8.0)
            .pt(10.0)
            .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
        if let Some(address) = detail
            .address
            .as_deref()
            .filter(|address| !address.is_empty())
        {
            facts = facts.child(
                row()
                    .w_full()
                    .items_start()
                    .gap(14.0)
                    .child(
                        plain(
                            shared_word("gui.skillsTools.mcp.address", "Address"),
                            12.5,
                            450.0,
                            FAINT,
                        )
                        .w(96.0),
                    )
                    .child(
                        plain_mono(address.to_owned(), 12.5, 450.0, TEXT)
                            .grow(1.0)
                            .min_w(0.0)
                            .wrap_anywhere()
                            .help(address.to_owned()),
                    ),
            );
        }
        let mut tools_col = col().grow(1.0).min_w(0.0).gap(6.0).child(plain(
            shared_fill(
                "gui.skillsTools.mcp.tools_n",
                "{n} tools",
                &[("n", &server.tool_count.to_string())],
            ),
            12.5,
            450.0,
            TEXT,
        ));
        if !detail.tools.is_empty() {
            let mut chips = row().gap(5.0).flex_wrap();
            for tool_name in &detail.tools {
                chips = chips.child(st_pill(tool_name.clone(), PillTone::Mono));
            }
            tools_col = tools_col.child(chips);
        }
        facts = facts.child(
            row()
                .w_full()
                .items_start()
                .gap(14.0)
                .child(
                    plain(
                        shared_word("gui.skillsTools.mcp.tools", "Tools"),
                        12.5,
                        450.0,
                        FAINT,
                    )
                    .w(96.0),
                )
                .child(tools_col),
        );
        content = content.child(facts);
        if let Some(error) = &state.error {
            content = content.child(st_inline_err("mcp-detail-inline-error", error.as_str()));
        }
    }
    let body = col()
        .key("mcp-detail-body")
        .w_full()
        .max_h(dialog_body_max(layout))
        .scroll(ScrollSpec::default())
        .child(content)
        .scroll_bar_styled(overlay_bar());
    let footer = row()
        .w_full()
        .center_y()
        .gap(10.0)
        .padding(12.0)
        .px(22.0)
        .fill(color(ST_TRAY))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
        .child(el().grow(1.0))
        .child(
            st_button(
                "mcp-detail-done",
                &shared_word("gui.skillsTools.done", "Done"),
                StButtonStyle::Normal,
                false,
                true,
                None,
            )
            .on_press(State::close_mcp_detail),
        );
    let card = skills_dialog_card("mcp-detail-page", &name, layout, 560.0, |s: &mut State| {
        s.close_mcp_detail()
    })
    .child(head)
    .child(body)
    .child(footer);
    Some(skills_veil("mcp-detail-veil", card))
}

fn config_path_label(state: &State) -> String {
    state
        .about_config_path
        .clone()
        .filter(|path| !path.trim().is_empty())
        .unwrap_or_else(|| "~/.raven/config.json".into())
}

fn package_server_word(state_word: &str) -> String {
    match state_word {
        "connected" => shared_word("gui.skillsTools.mcp.connected", "Connected"),
        "connecting" => shared_word("gui.skillsTools.mcp.connecting", "Connecting"),
        "error" | "auth_required" => shared_word("gui.skillsTools.mcp.failed", "Connection failed"),
        "off" => shared_word("gui.skillsTools.plugins.server_off", "not started"),
        _ => shared_word("gui.skillsTools.plugins.server_idle", "not connected yet"),
    }
}

fn package_server_ink(server_state: &str) -> Tone {
    match server_state {
        "connected" => MOSS,
        "error" | "auth_required" => CLAY,
        "connecting" => GOLD,
        _ => FAINT,
    }
}

fn package_import_command(source: &str) -> String {
    if source.contains(char::is_whitespace) {
        format!("raven agent-plugins import \"{source}\"")
    } else {
        format!("raven agent-plugins import {source}")
    }
}

fn plugin_chip_meta(package: &AgentPluginRow) -> Option<(String, PillTone)> {
    match pkg_chip(package) {
        "restart" => Some((
            shared_word("gui.plug.needs_restart", "Needs restart"),
            PillTone::Warn,
        )),
        "problem" => Some((
            shared_word("gui.skillsTools.plugins.problem", "Has problems"),
            PillTone::Bad,
        )),
        "unimported" => Some((
            shared_word("gui.skillsTools.plugins.unimported", "Skills not imported"),
            PillTone::Neutral,
        )),
        _ => None,
    }
}

fn plugin_skills_line(package: &AgentPluginRow) -> String {
    let key = if package.skills_imported {
        "gui.skillsTools.plugins.skills_in"
    } else {
        "gui.skillsTools.plugins.skills_out"
    };
    let fallback = if package.skills_imported {
        "{n}, imported"
    } else {
        "{n}, not imported"
    };
    shared_fill(key, fallback, &[("n", &package.skills.len().to_string())])
}

fn plugin_copy_command(key: &str, command: String, small: bool) -> El {
    let copy_label = shared_word("gui.skillsTools.copy_cmd", "Copy command");
    let text_value = command.clone();
    let btn = row()
        .key(key)
        .role("button")
        .label(copy_label)
        .focusable(true)
        .size(if small { 24.0 } else { 24.0 }, 24.0)
        .center()
        .radius(6.0)
        .fill(Color::WHITE.alpha(0.10))
        .hover_fill(Color::WHITE.alpha(0.18))
        .child(glyph(&icons::COPY, 13.0, ST_CMD_FG))
        .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
            let text = text_value.clone();
            tx.copy_then(text, move |s: &mut State, result, _tx: &mut rune::Tx| {
                if result.is_ok() {
                    s.ext_status = Some(shared_word("gui.skillsTools.copied", "Copied"));
                }
            });
        });
    row()
        .w_full()
        .center_y()
        .gap(8.0)
        .padding(7.0)
        .px(10.0)
        .radius(9.0)
        .fill(color(ST_CMD_BG))
        .border_sides([1.0; 4], color(ST_CMD_LINE))
        .child(
            plain_mono(command, 11.5, 450.0, ST_CMD_FG)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        )
        .child(btn)
}

fn plugin_card(state: &State, package: &AgentPluginRow) -> El {
    let name = package.name.clone();
    let open_name = name.clone();
    let card_name = name.clone();
    let chip = plugin_chip_meta(package);
    let open_title = row()
        .key(format!("plugin-open-{name}"))
        .role("button")
        .label(name.clone())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .on_press(move |s: &mut State| s.open_plugin_detail(&open_name))
        .child(plain_mono(name.as_str(), 13.5, 600.0, TEXT).truncate());
    let mut tags = row().gap(5.0).center_y().flex_wrap();
    if !package.version.is_empty() {
        tags = tags.child(st_pill(package.version.clone(), PillTone::Mono));
    }
    if let Some((label, tone)) = chip.clone() {
        tags = tags.child(st_pill(label, tone));
    } else {
        tags = tags.child(st_pill(
            shared_word("gui.skillsTools.plugins.healthy", "Ready"),
            PillTone::Ok,
        ));
    }
    let mut body = col()
        .w_full()
        .padding(15.0)
        .px(16.0)
        .pb(13.0)
        .gap(10.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(11.0)
                .child(st_tile(plugin_tone(&name), 36.0, &icons::PLUGINS, 17.0))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(3.0)
                        .child(open_title)
                        .child(tags),
                ),
        );
    if !package.description.is_empty() {
        body = body.child(
            plain(package.description.as_str(), 12.5, 450.0, MUTED)
                .w_full()
                .max_lines(2),
        );
    }
    let mut facts = col().w_full().gap(6.0);
    facts = facts.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .gap(10.0)
            .child(plain(
                shared_word("gui.skillsTools.plugins.skills", "Skills"),
                12.5,
                450.0,
                FAINT,
            ))
            .child(plain(plugin_skills_line(package), 12.5, 450.0, MUTED)),
    );
    for server in &package.mcp.servers {
        facts = facts.child(
            row()
                .key(format!("plugin-server-{name}-{}", server.name))
                .w_full()
                .center_y()
                .justify_between()
                .gap(10.0)
                .child(plain_mono(server.name.clone(), 12.0, 450.0, FAINT).truncate())
                .child(
                    row()
                        .center_y()
                        .gap(6.0)
                        .child(status_dot(package_server_ink(&server.state)))
                        .child(plain(
                            package_server_word(&server.state),
                            12.0,
                            450.0,
                            MUTED,
                        )),
                ),
        );
    }
    body = body.child(facts);
    if !package.skills.is_empty() && !package.skills_imported {
        let command = package_import_command(&package.source);
        body = body.child(
            col()
                .key(format!("plugin-cli-{name}"))
                .w_full()
                .gap(6.0)
                .mt(2.0)
                .child(plain(
                    shared_word(
                        "gui.skillsTools.plugins.import_hint",
                        "To use its skills, run this on the Raven host:",
                    ),
                    11.5,
                    450.0,
                    FAINT,
                ))
                .child(plugin_copy_command(
                    &format!("plugin-copy-import-{name}"),
                    command,
                    false,
                )),
        );
    }
    let switchable = !package.mcp.servers.is_empty() || package.mcp.allowed;
    let foot_left: El = if switchable {
        let allowed = package.mcp.allowed;
        let switch_name = name.clone();
        let switch_label = shared_word(
            "gui.skillsTools.plugins.mcp_switch",
            "Start its MCP servers",
        );
        row()
            .key(format!("plugin-mcp-row-{name}"))
            .center_y()
            .gap(9.0)
            .child(plain(switch_label.clone(), 12.0, 500.0, TEXT))
            .child(st_switch(
                &format!("plugin-mcp-{name}"),
                allowed,
                &spaced(&name, &switch_label),
                None,
                !state.ext_packages_busy,
                move |s: &mut State| {
                    let current = s
                        .ext_packages
                        .iter()
                        .find(|package| package.name == switch_name)
                        .is_some_and(|package| package.mcp.allowed);
                    s.set_package_mcp(&switch_name, !current);
                },
            ))
    } else {
        plain_mono(package.source.clone(), 12.0, 450.0, MUTED).truncate()
    };
    let (tray_bg, tray_line, foot_ink) = match chip.as_ref().map(|(_, tone)| *tone) {
        Some(PillTone::Bad) => (ST_BAD_BG, ST_BAD_LINE, CLAY),
        Some(PillTone::Warn) => (ST_WARN_BG, ST_WARN_LINE, GOLD),
        _ => (ST_TRAY, ST_TRAY_LINE, FAINT),
    };
    let foot = row()
        .w_full()
        .center_y()
        .justify_between()
        .gap(10.0)
        .padding(9.0)
        .px(16.0)
        .fill(color(tray_bg))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(tray_line))
        .child(foot_left)
        .child(
            row()
                .center_y()
                .gap(3.0)
                .child(plain(
                    shared_word("gui.skillsTools.details", "Details"),
                    12.0,
                    500.0,
                    if foot_ink == FAINT { MUTED } else { foot_ink },
                ))
                .child(glyph(&icons::ARROW_RIGHT, 13.0, MUTED)),
        );
    col()
        .key(format!("plugin-{name}"))
        .w_full()
        .role("group")
        .label(name)
        .radius(15.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .shadow(1.0, 2.0, color(RING_2))
        .child(body)
        .child(foot)
        .on_press(move |s: &mut State| s.open_plugin_detail(&card_name))
}

fn plugins_list(state: &State, width: f32) -> El {
    let path = config_path_label(state);
    let mut meta = row().gap(10.0).center_y().flex_wrap().grow(1.0).min_w(0.0);
    if !state.ext_packages.is_empty() {
        meta = meta.child(mono_label(
            shared_fill(
                "gui.skillsTools.plugins.counter",
                "{n} packages",
                &[("n", &state.ext_packages.len().to_string())],
            ),
            12.5,
            600.0,
            MUTED,
        ));
    }
    meta = meta.child(
        plain(
            shared_fill(
                "gui.skillsTools.plugins.add_hint",
                "Packages are read from agentPlugins.packages in {path}.",
                &[("path", &path)],
            ),
            12.5,
            450.0,
            FAINT,
        )
        .wrap_anywhere(),
    );
    let mut page = col().key("plugins-pane").w_full().gap(16.0).child(
        row()
            .key("plugins-toolbar")
            .w_full()
            .center_y()
            .gap(10.0)
            .flex_wrap()
            .child(meta),
    );
    if state.ext_packages.is_empty() {
        page = page.child(st_empty_box(
            "plugins-empty",
            &icons::PLUGINS,
            Some(&shared_word(
                "gui.skillsTools.plugins.none",
                "No Agent Plugin package found",
            )),
            Some(&shared_word(
                "gui.skillsTools.plugins.none_sub",
                "Packages that follow the Agent Plugins format bring skills and MCP servers. List a package's folder in agentPlugins.packages to see it here.",
            )),
            None,
        ));
    } else {
        let (cols, cell_w) = grid_columns(width, 380.0, 16.0);
        let cards: Vec<El> = state
            .ext_packages
            .iter()
            .map(|package| plugin_card(state, package))
            .collect();
        page = page.child(card_grid(cards, cols, cell_w, 16.0));
    }
    if !state.ext_package_problems.is_empty() {
        let mut section = col()
            .key("plugins-problems")
            .w_full()
            .gap(11.0)
            .child(st_eyebrow(
                &shared_word(
                    "gui.skillsTools.plugins.path_problems",
                    "Paths that hold no usable package",
                ),
                Some(&state.ext_package_problems.len().to_string()),
                false,
            ));
        let mut card = col()
            .key("plugins-problem-card")
            .w_full()
            .gap(8.0)
            .padding(12.0)
            .px(15.0)
            .radius(12.0)
            .fill(color(ST_BAD_BG))
            .border_sides([1.0; 4], color(ST_BAD_LINE));
        for problem in &state.ext_package_problems {
            card = card.child(
                row()
                    .w_full()
                    .items_start()
                    .gap(8.0)
                    .child(glyph(&icons::ALERT, 15.0, CLAY))
                    .child(
                        plain_mono(coloned(&problem.path, &problem.reason), 12.0, 450.0, CLAY)
                            .grow(1.0)
                            .min_w(0.0)
                            .wrap_anywhere(),
                    ),
            );
        }
        section = section.child(card);
        page = page.child(section);
    }
    page
}

fn plugin_detail_modal(state: &State, layout: Layout) -> Option<El> {
    if !state.plugin_detail_open {
        return None;
    }
    let name = state.plugin_detail_name.clone();
    let package = state
        .ext_packages
        .iter()
        .find(|package| package.name == name);
    let Some(package) = package else {
        let card = skills_dialog_card(
            "plugin-detail-page",
            &name,
            layout,
            560.0,
            |s: &mut State| s.close_plugin_detail(),
        )
        .padding(18.0)
        .gap(12.0)
        .child(plain(
            crate::i18n::localize("This package is not installed.".into()),
            13.0,
            500.0,
            MUTED,
        ));
        return Some(skills_veil("plugin-detail-veil", card));
    };
    let chip = plugin_chip_meta(package);
    let mut tags = row()
        .key("plugin-detail-tags")
        .gap(5.0)
        .center_y()
        .flex_wrap();
    if !package.version.is_empty() {
        tags = tags.child(st_pill(package.version.clone(), PillTone::Mono));
    }
    if let Some((label, tone)) = chip.clone() {
        tags = tags.child(st_pill(label, tone));
    }
    let head = row()
        .w_full()
        .center_y()
        .gap(13.0)
        .padding(18.0)
        .px(22.0)
        .pb(16.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(st_tile(
            plugin_tone(&package.name),
            42.0,
            &icons::PLUGINS,
            20.0,
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(
                    plain_mono(package.name.as_str(), 16.0, 600.0, TEXT)
                        .key("plugin-detail-name")
                        .truncate(),
                )
                .child(tags),
        )
        .child(
            st_icon_button(
                "plugin-detail-close",
                &icons::CLOSE,
                &shared_word("gui.close", "Close"),
                true,
            )
            .on_press(State::close_plugin_detail),
        );
    let mut content = col().w_full().gap(14.0).padding(18.0).px(22.0).pb(22.0);

    if !package.description.is_empty() {
        content =
            content.child(plain(package.description.as_str(), 13.0, 450.0, MUTED).wrap_anywhere());
    }
    let problems: Vec<&String> = package
        .notes
        .iter()
        .chain(package.problems.iter())
        .chain(package.mcp.problems.iter())
        .collect();
    for (index, text) in problems.iter().enumerate() {
        content = content.child(st_callout(
            &format!("plugin-detail-note-{index}"),
            text.as_str(),
            true,
        ));
    }
    let switchable = !package.mcp.servers.is_empty() || package.mcp.allowed;
    if switchable {
        let allowed = package.mcp.allowed;
        let switch_name = package.name.clone();
        let switch_label = shared_word(
            "gui.skillsTools.plugins.mcp_switch",
            "Start its MCP servers",
        );
        content = content.child(
            row()
                .key("plugin-detail-switch-row")
                .w_full()
                .center_y()
                .justify_between()
                .gap(14.0)
                .padding(12.0)
                .px(14.0)
                .radius(11.0)
                .fill(color(ST_TRAY))
                .border_sides([1.0; 4], color(ST_TRAY_LINE))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child(plain(switch_label.clone(), 13.0, 600.0, TEXT))
                        .child(plain(
                            shared_word(
                                "gui.skillsTools.plugins.mcp_switch_sub",
                                "Applies after Raven restarts.",
                            ),
                            12.0,
                            450.0,
                            FAINT,
                        )),
                )
                .child(st_switch(
                    "plugin-detail-switch",
                    allowed,
                    &switch_label,
                    None,
                    !state.ext_packages_busy,
                    move |s: &mut State| {
                        let current = s
                            .ext_packages
                            .iter()
                            .find(|package| package.name == switch_name)
                            .is_some_and(|package| package.mcp.allowed);
                        s.set_package_mcp(&switch_name, !current);
                    },
                )),
        );
    }
    let mut facts = col()
        .key("plugin-detail-facts")
        .w_full()
        .gap(8.0)
        .mt(2.0)
        .pt(10.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    facts = facts.child(
        row()
            .w_full()
            .items_start()
            .gap(14.0)
            .child(
                plain(
                    shared_word("gui.skillsTools.plugins.source", "Source"),
                    12.5,
                    450.0,
                    FAINT,
                )
                .w(96.0),
            )
            .child(
                plain_mono(package.source.clone(), 12.0, 450.0, TEXT)
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap_anywhere()
                    .help(package.source.clone()),
            ),
    );
    let mut skills_col = col().grow(1.0).min_w(0.0).gap(6.0).child(plain(
        plugin_skills_line(package),
        12.5,
        450.0,
        TEXT,
    ));
    if !package.skills.is_empty() {
        let mut chips = row().gap(5.0).flex_wrap();
        for skill in &package.skills {
            chips = chips.child(st_pill(skill.clone(), PillTone::Mono));
        }
        skills_col = skills_col.child(chips);
    }
    facts = facts.child(
        row()
            .w_full()
            .items_start()
            .gap(14.0)
            .child(
                plain(
                    shared_word("gui.skillsTools.plugins.skills", "Skills"),
                    12.5,
                    450.0,
                    FAINT,
                )
                .w(96.0),
            )
            .child(skills_col),
    );
    for server in &package.mcp.servers {
        let mut col_el = col().grow(1.0).min_w(0.0).gap(2.0).child(
            row()
                .gap(6.0)
                .center_y()
                .flex_wrap()
                .child(plain_mono(server.name.clone(), 12.0, 450.0, TEXT))
                .child(plain(
                    package_server_word(&server.state),
                    12.0,
                    450.0,
                    FAINT,
                )),
        );
        if let Some(error) = server.error.as_deref().filter(|error| !error.is_empty()) {
            col_el = col_el.child(plain_mono(error.to_owned(), 11.5, 450.0, CLAY).wrap_anywhere());
        }
        facts = facts.child(
            row()
                .w_full()
                .items_start()
                .gap(14.0)
                .child(
                    plain(
                        shared_word("gui.skillsTools.plugins.server", "MCP server"),
                        12.5,
                        450.0,
                        FAINT,
                    )
                    .w(96.0),
                )
                .child(col_el),
        );
    }
    content = content.child(facts);
    if !package.skills.is_empty() && !package.skills_imported {
        content = content.child(
            col()
                .key("plugin-detail-cli")
                .w_full()
                .gap(6.0)
                .child(plain(
                    shared_word(
                        "gui.skillsTools.plugins.import_hint",
                        "To use its skills, run this on the Raven host:",
                    ),
                    11.5,
                    450.0,
                    FAINT,
                ))
                .child(plugin_copy_command(
                    "plugin-detail-copy",
                    package_import_command(&package.source),
                    false,
                )),
        );
    }
    if let Some(status) = &state.ext_status {
        content = content.child(plain(status.as_str(), 11.5, 450.0, MUTED));
    }
    if let Some(error) = &state.error {
        content = content.child(st_inline_err("plugin-detail-inline-error", error.as_str()));
    }
    let body = col()
        .key("plugin-detail-body")
        .w_full()
        .max_h(dialog_body_max(layout))
        .scroll(ScrollSpec::default())
        .child(content)
        .scroll_bar_styled(overlay_bar());
    let footer = row()
        .w_full()
        .center_y()
        .gap(10.0)
        .padding(12.0)
        .px(22.0)
        .fill(color(ST_TRAY))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
        .child(el().grow(1.0))
        .child(
            st_button(
                "plugin-detail-done",
                &shared_word("gui.skillsTools.done", "Done"),
                StButtonStyle::Normal,
                false,
                true,
                None,
            )
            .on_press(State::close_plugin_detail),
        );
    let card = skills_dialog_card(
        "plugin-detail-page",
        &name,
        layout,
        560.0,
        |s: &mut State| s.close_plugin_detail(),
    )
    .child(head)
    .child(body)
    .child(footer);
    Some(skills_veil("plugin-detail-veil", card))
}

fn skills_overlays(state: &State, layout: Layout) -> Vec<El> {
    let mut out = Vec::new();
    if !state.skills_open {
        return out;
    }
    if state.skill_detail_open {
        out.push(skill_detail_modal(state, layout));
        if state.skill_uninstall_confirm {
            out.push(skill_uninstall_confirm_modal(state, layout));
        }
    }
    if state.tool_detail_open
        && let Some(modal) = tool_detail_modal(state, layout)
    {
        out.push(modal);
    }
    if state.mcp_detail_open
        && let Some(modal) = mcp_detail_modal(state, layout)
    {
        out.push(modal);
    }
    if state.plugin_detail_open
        && let Some(modal) = plugin_detail_modal(state, layout)
    {
        out.push(modal);
    }
    if !state.hub_detail_id.is_empty()
        && let Some(modal) = hub_detail_modal(state, layout)
    {
        out.push(modal);
    }
    if !state.hub_install_id.is_empty()
        && let Some(modal) = hub_install_modal(state, layout)
    {
        out.push(modal);
    }
    if let Some(modal) = hub_remove_confirm_modal(state, layout) {
        out.push(modal);
    }
    out
}

fn skills_tab_panel(state: &State, layout: Layout) -> El {
    let width = (layout.width - 52.0).max(200.0);
    if !state.skills_loaded {
        return skills_wait_view(state);
    }
    match state.skills_tab {
        SkillsTab::Skills => {
            let body = col()
                .key("skills-pane")
                .w_full()
                .gap(18.0)
                .child(skills_view_tabs(state))
                .child(match state.skills_view {
                    SkillsView::All => skills_all_body(state, width),
                    SkillsView::Hub => hub_body(state, width, layout.width),
                });
            page_scroll(
                body.grow(1.0).min_h(0.0).scroll(ScrollSpec::default()),
                "skills-list",
            )
        }
        SkillsTab::Tools => {
            let body = tools_list(state, width, layout.width);
            page_scroll(
                body.grow(1.0).min_h(0.0).scroll(ScrollSpec::default()),
                "tools-list",
            )
        }
        SkillsTab::Mcp => {
            let body = mcp_list(state, width);
            page_scroll(
                body.grow(1.0).min_h(0.0).scroll(ScrollSpec::default()),
                "mcp-list",
            )
        }
        SkillsTab::Plugins => {
            if !state.ext_packages_loaded {
                return skills_wait_view(state);
            }
            let body = plugins_list(state, width);
            page_scroll(
                body.grow(1.0).min_h(0.0).scroll(ScrollSpec::default()),
                "plugins-list",
            )
        }
    }
}

fn skills_page(state: &State, layout: Layout) -> El {
    let mut panel = col()
        .key("skills-page")
        .w_full()
        .h_full()
        .pt(24.0)
        .pr(26.0)
        .pb(60.0)
        .pl(26.0)
        .gap(18.0)
        .fill(color(PAGE));
    let compact = layout.width <= COMPACT;
    let mut header = col().w_full().gap(12.0).child(page_bar(
        &shared_word("gui.skillsTools.title", "Skills & Tools"),
        if !compact {
            vec![skills_tab_row(state)]
        } else {
            Vec::new()
        },
        "skills-close",
        State::close_skills,
    ));
    if compact {
        header = header.child(skills_tab_row(state));
    }
    panel = panel.child(header);
    if let Some(error) = &state.error {
        panel = panel.child(
            plain(error.as_str(), 13.0, 500.0, CLAY)
                .key("skills-error")
                .role("alert")
                .wrap_anywhere(),
        );
    }
    panel = panel.child(
        panel_entrance(skills_tab_panel(state, layout))
            .grow(1.0)
            .min_h(0.0),
    );
    if let Some(status) = &state.ext_status {
        panel = panel.child(
            plain(status.as_str(), 12.0, 500.0, MUTED)
                .key("skills-status")
                .wrap_anywhere(),
        );
    }
    panel
}

fn join_path(dir: &str, name: &str) -> String {
    if dir.is_empty() {
        name.to_owned()
    } else {
        format!("{dir}/{name}")
    }
}

fn file_size(size: u64) -> String {
    if size >= 1_048_576 {
        format!("{:.1}M", size as f64 / 1_048_576.0)
    } else if size >= 1_024 {
        format!("{:.1}k", size as f64 / 1_024.0)
    } else {
        format!("{size} B")
    }
}

/// The applications a file can be handed to on the host, the way the
/// web client offers the ones the host has.
fn open_with_menu(state: &State, path: &str, apps: &[&str]) -> El {
    let current = state.app_for(path);
    let mut menu = col()
        .key("open-with-menu")
        .w(220.0)
        .padding(7.0)
        .gap(4.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE));
    let now = shared_word("gui.ws.open_with_now", "Current");
    for app in apps {
        let name = (*app).to_owned();
        let taken = name.clone();
        let file = path.to_owned();
        let chosen = current.as_deref() == Some(name.as_str());
        let row_label = if chosen {
            crate::i18n::fill(
                "{a} \u{b7} {b}",
                &[("a", name.as_str()), ("b", now.as_str())],
            )
        } else {
            name.clone()
        };
        menu = menu.child(
            row()
                .key(format!(
                    "open-with-{}",
                    name.to_lowercase().replace(' ', "-")
                ))
                .role("button")
                .label(row_label.as_str())
                .focusable(true)
                .w_full()
                .gap(6.0)
                .h(20.0)
                .px(4.5)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(label(row_label.as_str(), 10.5, 600.0, MUTED))
                .on_press(move |s: &mut State| s.open_file_with(file.clone(), taken.clone())),
        );
    }
    let default_row = path.to_owned();
    let default_label = shared_word("gui.ws.open_with_default", "Host default");
    menu = menu
        .child(el().w_full().h(1.0).fill(color(RULE)).my(2.0))
        .child(
            row()
                .key("open-with-default")
                .role("button")
                .label(default_label.as_str())
                .focusable(true)
                .w_full()
                .gap(6.0)
                .h(20.0)
                .px(4.5)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(label(default_label.as_str(), 10.5, 600.0, MUTED))
                .on_press(move |s: &mut State| s.open_file_default(default_row.clone())),
        );
    menu
}

/// The rows of a spreadsheet: the first line names the columns, and the
/// lines after it are the rows, the way the web client reads them.
fn csv_rows(path: &str, content: &str) -> Vec<Vec<String>> {
    let tab = path.to_ascii_lowercase().ends_with(".tsv");
    content
        .replace('\r', "")
        .lines()
        .filter(|line| !line.is_empty())
        .take(500)
        .map(|line| {
            line.split(if tab { '\t' } else { ',' })
                .map(str::to_owned)
                .collect()
        })
        .collect()
}

/// A spreadsheet reads as a table: the columns named by its first line, and
/// the rows after it, each cell in the column's own width.
fn csv_table(path: &str, content: &str) -> El {
    let rows = csv_rows(path, content);
    if rows.is_empty() {
        return label("This spreadsheet is empty.", 12.0, 450.0, MUTED);
    }
    let columns = rows.iter().map(Vec::len).max().unwrap_or(0);
    let mut widths = vec![0usize; columns];
    for row in &rows {
        for (index, cell) in row.iter().enumerate() {
            widths[index] = widths[index].max(cell.chars().count());
        }
    }
    let mut table = col().key("csv-table").w_full().gap(2.0);
    for (index, cells) in rows.iter().enumerate() {
        let header = index == 0;
        let mut line = row().w_full().gap(0.0);
        for (column, cell) in cells.iter().enumerate() {
            let width = widths[column].min(40) as f32 * 6.6 + 10.0;
            line = line.child(
                text(cell.as_str())
                    .font(
                        TextStyle::new(11.0, if header { 650.0 } else { 450.0 })
                            .mono()
                            .lh(15.0),
                    )
                    .color(color(if header { TEXT } else { MUTED }))
                    .w(width)
                    .truncate(),
            );
        }
        table = table.child(line);
    }
    table
}

/// Whether a file is a spreadsheet: the two kinds the web client reads as a
/// table.
fn is_spreadsheet(path: &str) -> bool {
    let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
    matches!(file_extension(name).as_str(), "csv" | "tsv")
}

/// Whether a file is a JSON document: the kind the web client reads as a
/// tree.
fn is_json(path: &str) -> bool {
    let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
    file_extension(name) == "json"
}

const JSON_NODE_BUDGET: usize = 4000;
const JSON_PARSE_MAX_BYTES: usize = 2 * 1024 * 1024;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum JsonLeafKind {
    Null,
    Bool,
    Number,
    Str,
}

enum JsonKey {
    Field(String),
    Index(usize),
}

struct JsonNode {
    key: Option<JsonKey>,
    value: JsonNodeValue,
}

enum JsonNodeValue {
    Leaf {
        text: String,
        kind: JsonLeafKind,
    },
    Container {
        array: bool,
        entries: Vec<JsonNode>,
        capped: bool,
    },
}

fn json_tree(content: &str) -> Option<JsonNode> {
    if content.len() > JSON_PARSE_MAX_BYTES {
        return None;
    }
    let value: serde_json::Value = serde_json::from_str(content).ok()?;
    let mut remaining = JSON_NODE_BUDGET;
    Some(json_node(&value, None, &mut remaining))
}

fn json_node(value: &serde_json::Value, key: Option<JsonKey>, remaining: &mut usize) -> JsonNode {
    *remaining = remaining.saturating_sub(1);
    match value {
        serde_json::Value::Object(map) => {
            let mut entries = Vec::new();
            let mut capped = false;
            for (name, child) in map {
                if *remaining == 0 {
                    capped = true;
                    break;
                }
                entries.push(json_node(
                    child,
                    Some(JsonKey::Field(name.clone())),
                    remaining,
                ));
            }
            JsonNode {
                key,
                value: JsonNodeValue::Container {
                    array: false,
                    entries,
                    capped,
                },
            }
        }
        serde_json::Value::Array(items) => {
            let mut entries = Vec::new();
            let mut capped = false;
            for (index, child) in items.iter().enumerate() {
                if *remaining == 0 {
                    capped = true;
                    break;
                }
                entries.push(json_node(child, Some(JsonKey::Index(index)), remaining));
            }
            JsonNode {
                key,
                value: JsonNodeValue::Container {
                    array: true,
                    entries,
                    capped,
                },
            }
        }
        serde_json::Value::Null => JsonNode {
            key,
            value: JsonNodeValue::Leaf {
                text: "null".into(),
                kind: JsonLeafKind::Null,
            },
        },
        serde_json::Value::Bool(flag) => JsonNode {
            key,
            value: JsonNodeValue::Leaf {
                text: flag.to_string(),
                kind: JsonLeafKind::Bool,
            },
        },
        serde_json::Value::Number(number) => JsonNode {
            key,
            value: JsonNodeValue::Leaf {
                text: number.to_string(),
                kind: JsonLeafKind::Number,
            },
        },
        serde_json::Value::String(text) => JsonNode {
            key,
            value: JsonNodeValue::Leaf {
                text: serde_json::to_string(text).unwrap_or_else(|_| format!("\"{text}\"")),
                kind: JsonLeafKind::Str,
            },
        },
    }
}

fn json_key_text(key: &JsonKey) -> String {
    match key {
        JsonKey::Field(name) => {
            serde_json::to_string(name).unwrap_or_else(|_| format!("\"{name}\""))
        }
        JsonKey::Index(index) => index.to_string(),
    }
}

fn json_leaf_color(kind: JsonLeafKind) -> Tone {
    match kind {
        JsonLeafKind::Str => GREEN,
        JsonLeafKind::Number => GOLD,
        JsonLeafKind::Bool | JsonLeafKind::Null => ERROR,
    }
}

fn push_styled(content: &mut String, spans: &mut Vec<rune::Span>, part: &str, ink: Tone) {
    let start = content.len();
    content.push_str(part);
    let end = content.len();
    if end > start {
        spans.push(rune::Span::new(start, end).color(color(ink)));
    }
}

fn json_node_open(depth: usize, flipped: bool) -> bool {
    (depth < 2) ^ flipped
}

fn json_view(state: &State, content: &str, path: &str) -> Option<El> {
    let tree = json_tree(content)?;
    Some(
        col()
            .key("json-tree")
            .w_full()
            .gap(1.0)
            .child(json_node_el(state, path, "root", 0, &tree)),
    )
}

fn json_node_el(state: &State, path: &str, node_path: &str, depth: usize, node: &JsonNode) -> El {
    match &node.value {
        JsonNodeValue::Leaf { text: leaf, kind } => {
            let mut line = String::new();
            let mut spans: Vec<rune::Span> = Vec::new();
            if let Some(key) = &node.key {
                push_styled(&mut line, &mut spans, &json_key_text(key), TEXT);
                push_styled(&mut line, &mut spans, ": ", FAINT);
            }
            push_styled(&mut line, &mut spans, leaf, json_leaf_color(*kind));
            text(line.as_str())
                .key(format!("json-leaf-{node_path}"))
                .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                .color(color(TEXT))
                .spans(spans)
                .px(4.0)
                .selectable(true)
                .wrap_anywhere()
        }
        JsonNodeValue::Container {
            array,
            entries,
            capped,
        } => {
            let flip = format!("{path}\u{1f}{node_path}");
            let open = json_node_open(depth, state.workspace_json_flipped.contains(&flip));
            let open_bracket = if *array { "[" } else { "{" };
            let close_bracket = if *array { "]" } else { "}" };
            let mut label = String::new();
            let mut spans: Vec<rune::Span> = Vec::new();
            push_styled(
                &mut label,
                &mut spans,
                if open { "\u{25be} " } else { "\u{203a} " },
                FAINT,
            );
            if let Some(key) = &node.key {
                push_styled(&mut label, &mut spans, &json_key_text(key), TEXT);
                push_styled(&mut label, &mut spans, ": ", FAINT);
            }
            push_styled(&mut label, &mut spans, open_bracket, FAINT);
            if !open {
                let count = crate::i18n::fill("{n} items", &[("n", &entries.len().to_string())]);
                push_styled(&mut label, &mut spans, &format!(" {count} "), FAINT);
                push_styled(&mut label, &mut spans, close_bracket, FAINT);
            }
            let summary = row()
                .key(format!("json-node-{node_path}"))
                .role("button")
                .label(label.clone())
                .focusable(true)
                .press_on_return()
                .w_full()
                .gap(4.0)
                .px(4.0)
                .py(1.0)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(
                    text(label.as_str())
                        .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                        .color(color(TEXT))
                        .spans(spans)
                        .grow(1.0)
                        .min_w(0.0)
                        .selectable(true),
                )
                .on_press({
                    let flip = flip.clone();
                    move |s: &mut State| s.toggle_json_node(flip.clone())
                });
            let mut wrapper = col().w_full().gap(0.0).child(summary);
            if open {
                let mut children = col()
                    .key(format!("json-children-{node_path}"))
                    .min_w(0.0)
                    .gap(1.0);
                if entries.is_empty() {
                    let empty = if *array { "[]" } else { "{}" };
                    children = children.child(
                        text(empty)
                            .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                            .color(color(FAINT))
                            .px(4.0)
                            .selectable(true),
                    );
                } else {
                    for (index, child) in entries.iter().enumerate() {
                        children = children.child(json_node_el(
                            state,
                            path,
                            &format!("{node_path}.{index}"),
                            depth + 1,
                            child,
                        ));
                    }
                }
                if *capped {
                    children = children.child(
                        text(
                            crate::i18n::localize("... the rest is only in the source view".into())
                                .as_str(),
                        )
                        .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                        .color(color(FAINT))
                        .px(4.0)
                        .selectable(true)
                        .wrap_anywhere(),
                    );
                }
                wrapper = wrapper.child(
                    col().w_full().pl(14.0).child(
                        children
                            .w_full()
                            .pl(8.0)
                            .border_sides([0.0, 0.0, 0.0, 1.0], color(FAINT).alpha(0.35)),
                    ),
                );
            }
            wrapper
        }
    }
}

fn json_value(value: &serde_json::Value) -> String {
    match value {
        serde_json::Value::String(text) => format!("\"{text}\""),
        serde_json::Value::Null => "null".to_string(),
        other => other.to_string(),
    }
}

/// The kinds of file the web client reads as code: the ones it numbers
/// the lines of.
const CODE_EXTENSIONS: [&str; 38] = [
    "c", "cfg", "conf", "cpp", "css", "diff", "env", "go", "h", "htm", "html", "ini", "java", "js",
    "json", "jsonl", "jsx", "kt", "log", "lua", "patch", "php", "pl", "py", "pyi", "rb", "rs",
    "sh", "sql", "swift", "toml", "ts", "tsx", "txt", "vue", "yaml", "yml", "zsh",
];

/// Whether a file is a code file: the kinds the web client numbers the
/// lines of.
fn is_code(path: &str) -> bool {
    let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
    CODE_EXTENSIONS.contains(&file_extension(name).as_str())
}

/// A code file reads as the lines it is: each line numbered, the way the
/// web client draws it. A long file starts with the first window of lines and
/// offers the rest on demand.
fn code_lines(state: &State, content: &str) -> El {
    let all: Vec<&str> = content.lines().collect();
    let shown = all.len().min(state.file_lines_limit);
    let mut lines = col().key("code-lines").w_full().gap(0.0);
    for (index, line) in all.iter().take(shown).enumerate() {
        let number = format!("{:>4}", index + 1);
        lines = lines.child(
            row()
                .w_full()
                .gap(8.0)
                .child(
                    text(number.as_str())
                        .font(TextStyle::new(10.5, 450.0).mono().lh(16.0))
                        .color(color(MUTED))
                        .w(28.0),
                )
                .child(
                    text(*line)
                        .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                        .color(color(TEXT))
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
    }
    if all.len() > shown {
        let more = crate::i18n::fill("Show {n} more", &[("n", &(all.len() - shown).to_string())]);
        let control = row()
            .key("code-lines-more")
            .role("button")
            .label(more.as_str())
            .focusable(true)
            .press_on_return()
            .mt(4.0)
            .h(26.0)
            .px(8.0)
            .radius(6.0)
            .hover_fill(color(WASH))
            .child(label(more.as_str(), 11.5, 600.0, GOLD));
        lines = lines.child(control.on_press(|s: &mut State| s.show_more_file_lines()));
    }
    lines
}

/// How far under the top of the document a heading lands when the
/// outline takes the reader there.
const OUTLINE_LEAD: f32 = 12.0;

/// How far under the top of the document a note lands when a reference
/// takes the reader there.
const FOOTNOTE_LEAD: f32 = 12.0;

/// The key one heading of a document is drawn under, so that a press on
/// the outline can take the reader to it.
fn heading_key(index: usize) -> String {
    format!("md-h{index}")
}

/// The body of a file: a markdown file is read as the prose it is, the
/// way the web client reads it, and every other file is shown as the text it
/// holds.
fn file_body(state: &State, path: &str, content: &str, source: bool, mono: bool) -> El {
    if !source && crate::app::is_html_path(path) {
        return html_page_note(state, path);
    }
    if looks_binary(content) {
        return undrawn_file(state, path);
    }
    if !source && is_spreadsheet(path) {
        return csv_table(path, content);
    }
    if !source
        && is_json(path)
        && let Some(tree) = json_view(state, content, path)
    {
        return tree;
    }
    if !source && is_markdown(path) {
        let kit = raven_kit(light_mode());
        let host_local = state.host_is_local;
        let (body, footnotes) = crate::app::split_footnotes(content);
        let headings = crate::app::markdown_headings(&body);
        let paths = crate::app::PathIndex::of(state);
        let code_surface = format!("file:{path}");
        let code_copied = state.code_copied_block(&code_surface);
        // The addresses the document gives its own headings: a link that
        // names one takes the reader there.
        let mut anchors: BTreeMap<String, String> = BTreeMap::new();
        for (index, heading) in headings.iter().enumerate() {
            let key = heading_key(index);
            anchors.insert(crate::app::heading_slug(&heading.text), key.clone());
            anchors.insert(heading.text.to_lowercase(), key);
        }
        let mut document = col().key("file-markdown-doc").w_full().gap(16.0).child(
            Markdown::new(&body)
                .key("file-markdown")
                .block_keys(
                    headings
                        .iter()
                        .enumerate()
                        .map(|(index, heading)| (heading.offset, heading_key(index))),
                )
                .selectable(true)
                .wrap_code(true)
                .input_transform(chip_transform(host_local))
                .code_link(color(LINK), move |code: &str| paths.target(code))
                .code_frame(code_copy_frame(code_surface.clone(), code_copied))
                .code_frame_key((light_mode(), code_surface, code_copied))
                .link_pill(move |url| path_pill(url, host_local))
                .link_pill_key((light_mode(), host_local))
                .link_targets(move |url| crate::app::link_visible(url, host_local))
                .link_help(crate::app::link_help)
                .link_help_key(())
                .on_link_tx({
                    let anchors = anchors.clone();
                    move |s: &mut State, url: &str, tx: &mut rune::Tx| {
                        if let Some(fragment) = url.strip_prefix('#')
                            && let Some(key) = anchors.get(&fragment.to_lowercase())
                        {
                            tx.scroll_key_to(key.clone(), OUTLINE_LEAD);
                            return;
                        }
                        open_prose(s, url, tx)
                    }
                })
                .render(&prose(&kit)),
        );
        if !footnotes.is_empty() {
            document = document.child(footnote_notes(state, &footnotes, &kit, path));
        }
        return document;
    }
    if is_code(path) {
        return code_lines(state, content);
    }
    if mono {
        return text(content)
            .color(color(TEXT))
            .font(TextStyle::new(11.5, 450.0).mono().lh(17.0))
            .wrap_anywhere()
            .selectable(true);
    }
    label(content, 12.0, 450.0, MUTED).wrap_anywhere()
}

/// The title the button that opens a file carries: the application the
/// reader picked for that kind of file, or the host's own.
fn open_title(state: &State, path: &str) -> String {
    match state.app_for(path) {
        Some(app) => shared_fill(
            "gui.ws.open_with_app",
            "Open in {a}",
            &[("a", app.as_str())],
        ),
        None => shared_word("gui.ws.open_with_host", "Open in default app"),
    }
}

/// The name the host's file manager has, so the button that shows a file
/// there says what it will do.
fn reveal_label(platform: &str) -> String {
    match platform {
        "mac" => shared_word("gui.ws.reveal_finder", "Reveal in Finder"),
        "windows" => shared_word("gui.ws.reveal_explorer", "Show in File Explorer"),
        _ => shared_word("gui.ws.reveal_folder", "Show in file manager"),
    }
}

fn html_open_button(state: &State, path: &str) -> El {
    let open = path.to_owned();
    caption_button_tx(
        "workspace-html-open",
        "Open in browser",
        state.can_switch(),
        move |s: &mut State, tx: &mut rune::Tx| {
            s.open_workspace_file_in_browser(&open, tx);
        },
    )
}

/// The card an HTML file wears where the client cannot draw a page: the
/// source view still shows its markup, and this says where it can be seen.
fn html_page_note(state: &State, path: &str) -> El {
    col()
        .key("workspace-html-note")
        .w_full()
        .gap(10.0)
        .padding(14.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            label(
                crate::i18n::localize("This page cannot be drawn here.".into()).as_str(),
                13.0,
                600.0,
                TEXT,
            )
            .wrap_anywhere(),
        )
        .child(html_open_button(state, path))
}

fn html_preview(state: &State, path: &str) -> El {
    #[cfg(target_arch = "wasm32")]
    let note = "Static preview. Scripts and external resources are disabled.";
    #[cfg(not(target_arch = "wasm32"))]
    let note = "Text and basic formatting only. Scripts and external resources are disabled.";
    let open = path.to_owned();
    let controls = col()
        .key("workspace-html-note")
        .w_full()
        .gap(4.0)
        .child(label(note, 11.5, 450.0, MUTED).w_full().wrap_anywhere())
        .child(caption_button_tx(
            "workspace-html-open",
            "Open in browser",
            state.can_switch(),
            move |s: &mut State, tx: &mut rune::Tx| {
                s.open_workspace_file_in_browser(&open, tx);
            },
        ));
    let body = if let Some(problem) = state.workspace_html.problem {
        label(problem, 13.0, 500.0, MUTED)
            .key("workspace-html-unavailable")
            .wrap_anywhere()
    } else {
        #[cfg(not(target_arch = "wasm32"))]
        let page = text_input(
            &state.workspace_html.document,
            TextStyle::new(15.0, 450.0).lh(23.0),
        )
        .label(crate::i18n::localize("Static HTML preview".into()))
        .read_only(true)
        .indent_with_tab(false)
        .on_edit(|s: &mut State| &mut s.workspace_html.document)
        .key("workspace-html-page")
        .w_full()
        .padding(16.0)
        .color(color(TEXT));
        #[cfg(not(target_arch = "wasm32"))]
        let page = col()
            .key("workspace-html-scroll")
            .scroll(ScrollSpec::default())
            .fill(color(PANEL))
            .child(page);
        #[cfg(target_arch = "wasm32")]
        let page = match &state.workspace_html.slot {
            Some(slot) => el().key("workspace-html-page").native_view(slot),
            None => label("This page cannot be drawn here.", 13.0, 500.0, MUTED),
        };
        page.w_full().grow(1.0).min_h(0.0)
    };
    col()
        .key("workspace-preview")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(8.0)
        .child(controls)
        .child(body)
}

/// The card a file the client cannot draw wears: the mark of its kind,
/// what kind of file it is, and the way to open it on the host.
fn undrawn_file(state: &State, path: &str) -> El {
    let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
    let extension = file_extension(name);
    let letters: String = extension.chars().take(4).collect::<String>().to_uppercase();
    let upper = extension.to_uppercase();
    let kind = if extension.is_empty() {
        shared_word("gui.ws.file_not_text", "This file is not text")
    } else {
        shared_fill("gui.ws.file_kind", "{k} file", &[("k", upper.as_str())])
    };
    let open = path.to_owned();
    let open_label = open_title(state, path);
    col()
        .key("file-undrawn")
        .w_full()
        .gap(8.0)
        .child(
            col()
                .size(48.0, 60.0)
                .radius(6.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .center()
                .child(label(letters.as_str(), 13.0, 650.0, GOLD)),
        )
        .child(label(
            shared_word("gui.ws.file_binary", "No preview for this kind of file").as_str(),
            13.5,
            600.0,
            TEXT,
        ))
        .child(label(kind.as_str(), 12.0, 450.0, MUTED))
        .child(button(
            "file-undrawn-open",
            open_label.as_str(),
            true,
            state.can_switch(),
            move |s: &mut State| s.open_file(open.clone()),
        ))
}

/// Whether a file is a markdown document: the three extensions the web
/// client reads as prose.
fn is_markdown(path: &str) -> bool {
    let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
    matches!(file_extension(name).as_str(), "md" | "mdx" | "markdown")
}

#[cfg(test)]
mod workspace_tests;

#[cfg(test)]
mod diff_tests;

/// The header of a preview: the path of the file, and the actions that
/// act on it.
fn preview_header(state: &State, path: &str, compact: bool) -> El {
    let reveal = path.to_owned();
    let open = path.to_owned();
    let copy = path.to_owned();
    let rendered = is_markdown(path) || is_json(path) || crate::app::is_html_path(path);
    let apps = state.open_with_apps();
    let open_label = open_title(state, path);
    let rendered_label = shared_word("gui.ws.file_rendered", "Rendered");
    let source_label = shared_word("gui.ws.file_source", "Source");
    let toggle_label = if state.file_source {
        shared_word("gui.ws.show_rendered", "Show rendered")
    } else {
        shared_word("gui.ws.show_source", "Show source")
    };
    // The path takes a line of its own: the actions are wide, and a row that
    // held both left the path too short to read.
    col()
        .key("workspace-preview-header")
        .w_full()
        .gap(6.0)
        .child(mono_label(path, 12.5, 600.0, TEXT).w_full().truncate())
        .child(
            row()
                .w_full()
                .gap(8.0)
                .flex_wrap()
                .center_y()
                .child(if !rendered {
                    col()
                } else if compact {
                    caption_button(
                        "workspace-source",
                        toggle_label.as_str(),
                        true,
                        State::toggle_file_source,
                    )
                } else {
                    segmented_control(
                        "workspace-view-mode",
                        vec![
                            segmented_item(
                                "workspace-mode-rendered",
                                rendered_label.as_str(),
                                !state.file_source,
                                None,
                                |s: &mut State| s.set_file_source(false),
                            ),
                            segmented_item(
                                "workspace-source",
                                source_label.as_str(),
                                state.file_source,
                                None,
                                |s: &mut State| s.set_file_source(true),
                            ),
                        ],
                    )
                })
                .child(
                    if state.preview_page.is_none() && cfg!(target_arch = "wasm32") {
                        let target = path.to_owned();
                        caption_button(
                            "workspace-new-tab",
                            shared_word("gui.ws.file_newtab", "Open in a new tab").as_str(),
                            true,
                            move |s: &mut State| s.open_preview_tab(&target),
                        )
                    } else {
                        col()
                    },
                )
                .child(caption_button_tx(
                    "workspace-copy",
                    shared_word("gui.ws.copy_path_do", "Copy path").as_str(),
                    state.can_switch(),
                    move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&copy, tx),
                ))
                .child(caption_button(
                    "workspace-reveal",
                    reveal_label(&state.host_platform).as_str(),
                    state.can_switch(),
                    move |s: &mut State| s.reveal_file(reveal.clone()),
                ))
                .child(caption_button(
                    "workspace-open",
                    open_label.as_str(),
                    state.can_switch(),
                    move |s: &mut State| s.open_file(open.clone()),
                ))
                .child(if apps.is_empty() {
                    col()
                } else {
                    caption_button(
                        "workspace-open-with",
                        shared_word("gui.ws.open_with_pick", "Choose another app").as_str(),
                        true,
                        State::toggle_open_with_menu,
                    )
                }),
        )
}

fn pager_button(
    key: &str,
    title: &str,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let title = title.as_str();
    let control = row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(enabled)
        .disabled(!enabled)
        .h(24.0)
        .px(8.0)
        .center()
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(label(
            title,
            11.5,
            600.0,
            if enabled { TEXT } else { FAINT },
        ));
    if enabled {
        control.press_on_return().on_press(action)
    } else {
        control
    }
}

fn render_failed_note(state: &State, path: &str, detail: &str) -> El {
    let open = path.to_owned();
    let open_label = open_title(state, path);
    let title = shared_word(
        "gui.ws.render_failed",
        "This file could not be rendered as a PDF.",
    );
    let mut note = col()
        .key("workspace-render-failed")
        .w_full()
        .gap(8.0)
        .padding(12.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label(title.as_str(), 13.0, 600.0, TEXT));
    if !detail.is_empty() && detail != title {
        note = note.child(label(detail, 12.0, 450.0, MUTED).wrap_anywhere());
    }
    note.child(button(
        "workspace-render-open",
        open_label.as_str(),
        false,
        state.can_switch(),
        move |s: &mut State| s.open_file(open.clone()),
    ))
}

/// A PDF or Office document, drawn one page at a time by the gateway.
fn workspace_page_preview(state: &State, path: &str, compact: bool) -> El {
    let head = preview_header(state, path, compact);
    let body = if state.workspace_page_gone {
        label(
            shared_word("gui.ws.file_gone", "That file is no longer there.").as_str(),
            13.0,
            500.0,
            MUTED,
        )
        .key("workspace-file-gone")
    } else if let Some(detail) = state.workspace_page_error.as_deref() {
        render_failed_note(state, path, detail)
    } else if let Some(pixels) = state.workspace_page_image.as_ref() {
        let mut pane = col()
            .key("workspace-page")
            .w_full()
            .grow(1.0)
            .min_w(0.0)
            .min_h(0.0)
            .gap(8.0);
        let shown_page = state.workspace_page_number.max(1);
        if let Some(count) = state.workspace_page_count
            && count > 1
        {
            let page = shown_page;
            let busy = state.workspace_page_busy;
            let left = page > 1 && !busy;
            let right = page < count && !busy;
            let caption = crate::i18n::fill(
                "Page {p} of {n}",
                &[("p", &page.to_string()), ("n", &count.to_string())],
            );
            let mut pager = row().key("workspace-pager").w_full().gap(8.0).center_y();
            if left {
                pager = pager.child(pager_button(
                    "workspace-page-prev",
                    "Previous page",
                    true,
                    move |s: &mut State| s.show_workspace_page(page - 1),
                ));
            } else {
                pager = pager.child(pager_button(
                    "workspace-page-prev",
                    "Previous page",
                    false,
                    |_s: &mut State| {},
                ));
            }
            pager = pager.child(
                label(caption.as_str(), 12.0, 500.0, MUTED)
                    .key("workspace-page-caption")
                    .grow(1.0)
                    .center(),
            );
            if right {
                pager = pager.child(pager_button(
                    "workspace-page-next",
                    "Next page",
                    true,
                    move |s: &mut State| s.show_workspace_page(page + 1),
                ));
            } else {
                pager = pager.child(pager_button(
                    "workspace-page-next",
                    "Next page",
                    false,
                    |_s: &mut State| {},
                ));
            }
            pane = pane.child(pager);
        }
        let page_label = shared_fill(
            "gui.ws.page_n",
            "Page {n}",
            &[("n", &shown_page.to_string())],
        );
        pane = pane.child(
            el().key("workspace-page-image")
                .role("img")
                .label(page_label)
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .pixels_fit(pixels, SurfaceFit::Fit),
        );
        pane
    } else {
        let message = if state.workspace_page_busy {
            shared_word("gui.ws.file_rendering", "Rendering as PDF...")
        } else {
            shared_word("gui.ws.file_loading", "Reading...")
        };
        label(message.as_str(), 13.0, 500.0, MUTED).key("workspace-page-busy")
    };
    col()
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .gap(6.0)
        .child(head)
        .child(body)
}

/// The standalone preview window: one file and nothing else on the page.
fn preview_window_page(state: &State, width: f32) -> El {
    let mut panel = col()
        .key("preview-window")
        .w_full()
        .h_full()
        .padding(24.0)
        .gap(12.0)
        .fill(color(BASE));
    if let Some(error) = &state.error {
        panel = panel.child(
            label(error.as_str(), 13.0, 500.0, ERROR)
                .key("preview-window-error")
                .wrap_anywhere(),
        );
    }
    panel = panel.child(workspace_preview(state, width < 570.0));
    if let Some(status) = &state.workspace_status {
        panel =
            panel.child(label(status.as_str(), 12.0, 500.0, MUTED).key("preview-window-status"));
    }
    panel
}

/// The preview of the file the reader picked: a picture drawn, a file read
/// in the way its kind is read, and nothing yet when no file is picked.
fn workspace_preview(state: &State, compact: bool) -> El {
    if let Some(path) = state.workspace_page_path.as_deref() {
        return workspace_page_preview(state, path, compact);
    }
    if let Some(path) = state.workspace_image.as_deref() {
        let head = preview_header(state, path, compact);
        return match state.workspace_picture.as_ref() {
            Some(pixels) => col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .gap(6.0)
                .child(head)
                .child(
                    el().key("workspace-picture")
                        .w_full()
                        .grow(1.0)
                        .min_h(0.0)
                        .pixels_fit(pixels, SurfaceFit::Fit),
                ),
            None => col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .gap(6.0)
                .child(head)
                .child(
                    label(
                        state.workspace_read_error.clone().unwrap_or_else(|| {
                            if state.workspace_busy {
                                shared_word("gui.ws.file_loading", "Reading...")
                            } else {
                                shared_word(
                                    "gui.ws.img_broken",
                                    "This picture could not be drawn here.",
                                )
                            }
                        }),
                        13.0,
                        500.0,
                        MUTED,
                    )
                    .key("workspace-picture-missing"),
                ),
        };
    }
    if let Some(path) = &state.workspace_read_path {
        let pane = col().grow(1.0).min_w(0.0).gap(8.0).child(
            mono_label(path, 12.5, 600.0, TEXT)
                .key("workspace-read-path")
                .w_full()
                .truncate(),
        );
        if state.workspace_busy {
            return pane.child(
                label(
                    shared_word("gui.ws.file_loading", "Reading...").as_str(),
                    13.0,
                    500.0,
                    MUTED,
                )
                .key("workspace-reading"),
            );
        }
        let retry = path.clone();
        let error = state.workspace_read_error.clone().unwrap_or_else(|| {
            shared_word("gui.ws.file_unreadable", "This view cannot read files here")
        });
        return pane
            .child(
                label(error.as_str(), 13.0, 500.0, MUTED)
                    .key("workspace-read-error")
                    .wrap_anywhere(),
            )
            .child(caption_button(
                "workspace-read-retry",
                shared_word("gui.plug.retry", "Retry").as_str(),
                true,
                move |s: &mut State| s.read_file(retry.clone()),
            ));
    }
    match &state.workspace_preview {
        Some((path, content)) => {
            let mut pane = col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .min_h(0.0)
                .gap(6.0)
                .child(preview_header(state, path, compact));
            if !state.file_source && crate::app::is_html_path(path) {
                return pane.child(html_preview(state, path));
            }
            let headings = if !state.file_source && is_markdown(path) {
                crate::app::markdown_headings(content)
            } else {
                Vec::new()
            };
            let body = col()
                .key("workspace-preview")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .child(file_body(state, path, content, state.file_source, false));
            if headings.is_empty() {
                pane = pane.child(body);
            } else {
                pane = pane.child(
                    row()
                        .key("workspace-preview-split")
                        .w_full()
                        .grow(1.0)
                        .min_h(0.0)
                        .gap(12.0)
                        .child(document_outline(&headings))
                        .child(body),
                );
            }
            pane
        }
        None => col().w_full().grow(1.0).center().child(
            label(
                if state.workspace_busy {
                    shared_word("gui.ws.file_loading", "Reading...")
                } else {
                    shared_word("gui.ws.file_none", "No file open")
                }
                .as_str(),
                13.0,
                500.0,
                MUTED,
            )
            .key("workspace-preview-empty"),
        ),
    }
}

/// The notes a document collects at its end: what a reference in the
/// text sends the reader to.
fn footnote_notes(state: &State, footnotes: &[crate::app::Footnote], kit: &Kit, path: &str) -> El {
    let mut notes = col().key("footnotes").w_full().gap(8.0).child(label(
        crate::i18n::localize("Footnotes".into()),
        14.0,
        650.0,
        TEXT,
    ));
    for footnote in footnotes {
        let number = footnote.number.to_string();
        let surface = format!("file:{path}#fn-{}", footnote.number);
        let copied = state.code_copied_block(&surface);
        notes = notes.child(
            row()
                .key(format!("footnote-{}", footnote.number))
                .w_full()
                .gap(9.0)
                .items_start()
                .child(label(&number, 12.5, 650.0, GOLD))
                .child(
                    col().grow(1.0).min_w(0.0).child(
                        Markdown::new(&footnote.text)
                            .key(format!("footnote-markdown-{}", footnote.number))
                            .selectable(true)
                            .wrap_code(true)
                            .input_transform({
                                let host_local = state.host_is_local;
                                chip_transform(host_local)
                            })
                            .code_frame(code_copy_frame(surface.clone(), copied))
                            .code_frame_key((light_mode(), surface, copied))
                            .link_pill({
                                let host_local = state.host_is_local;
                                move |url: &str| path_pill(url, host_local)
                            })
                            .link_pill_key((light_mode(), state.host_is_local))
                            .link_targets({
                                let host_local = state.host_is_local;
                                move |url: &str| crate::app::link_visible(url, host_local)
                            })
                            .on_link_tx(|s: &mut State, url: &str, tx: &mut rune::Tx| {
                                open_prose(s, url, tx)
                            })
                            .render(&prose(kit)),
                    ),
                ),
        );
    }
    notes
}

/// The headings of a document, in a column beside it: a press on one takes
/// the reader to that part of the document, the way the web client's outline
/// does.
fn document_outline(headings: &[crate::app::MarkdownHeading]) -> El {
    let mut list = col()
        .key("document-outline")
        .role("navigation")
        .label(crate::i18n::localize("Outline".into()))
        .w(180.0)
        .h_full()
        .gap(1.0)
        .scroll(ScrollSpec::default())
        .child(
            row()
                .w_full()
                .center_y()
                .gap(5.0)
                .px(6.0)
                .py(2.0)
                .child(glyph(&icons::LIST_BULLET, 12.0, MUTED))
                .child(label(
                    crate::i18n::localize("Outline".into()).as_str(),
                    11.5,
                    600.0,
                    MUTED,
                )),
        );
    for (index, heading) in headings.iter().enumerate() {
        let key = heading_key(index);
        list = list.child(
            row()
                .key(format!("outline-{index}"))
                .role("button")
                .label(heading.text.as_str())
                .focusable(true)
                .w_full()
                .px(6.0)
                .py(2.0)
                .radius(5.0)
                .hover_fill(color(WASH))
                .ml(heading.level.saturating_sub(1) as f32 * 10.0)
                .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
                    tx.scroll_key_to(key.clone(), OUTLINE_LEAD);
                })
                .child(
                    label(heading.text.as_str(), 12.0, 600.0, TEXT)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                ),
        );
    }
    list
}

/// The folders the host holds: the files in the folder the reader is in.
fn workspace_file_list(state: &State, list_h: f32) -> El {
    let mut files = col()
        .key("workspace-files")
        .w_full()
        .max_h(list_h)
        .scroll(ScrollSpec::default())
        .gap(2.0);
    let Some(entries) = &state.workspace_entries else {
        return files.child(label(
            if state.workspace_busy {
                "Loading files..."
            } else {
                "No files loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    if entries.is_empty() {
        files = files.child(label("This folder is empty.", 12.0, 450.0, MUTED));
    }
    for entry in entries {
        let child_path = join_path(&state.workspace_path, &entry.name);
        let target = child_path.clone();
        let is_dir = entry.dir;
        let selected = state.workspace_read_path.as_ref() == Some(&child_path)
            || state
                .workspace_image
                .as_deref()
                .is_some_and(|path| path == child_path)
            || state
                .workspace_page_path
                .as_deref()
                .is_some_and(|path| path == child_path)
            || state
                .workspace_preview
                .as_ref()
                .is_some_and(|(path, _)| path == &child_path);
        let mut item = row()
            .key(format!("fs-{child_path}"))
            .role("button")
            .label(entry.name.as_str())
            .focusable(true)
            .h(32.0)
            .center_y()
            .gap(8.0)
            .px(8.0)
            .w_full()
            .radius(6.0)
            .fill(if selected {
                color(SELECTED)
            } else {
                Color::TRANSPARENT
            })
            .hover_fill(color(WASH))
            .child(
                el().size(6.0, 6.0)
                    .radius(3.0)
                    .fill(color(if is_dir { GOLD } else { RULE })),
            )
            .child(
                label(
                    if is_dir {
                        format!("{}/", entry.name)
                    } else {
                        entry.name.clone()
                    },
                    12.5,
                    500.0,
                    if is_dir { TEXT } else { MUTED },
                )
                .grow(1.0)
                .truncate(),
            )
            .child(label(
                if is_dir {
                    String::new()
                } else {
                    file_size(entry.size)
                },
                11.0,
                450.0,
                MUTED,
            ));
        item = if is_dir {
            item.on_press(move |s: &mut State| s.open_dir(target.clone()))
        } else {
            item.on_press(move |s: &mut State| s.read_file(target.clone()))
        };
        files = files.child(item);
    }
    files
}

/// The files the session changed: one row for each, the way the web client
fn workspace_page(state: &State, layout: Layout) -> El {
    let list_h = if layout.height < 620.0 { 96.0 } else { 280.0 };
    let mut panel = col()
        .key("workspace-page")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .padding(14.0)
        .gap(10.0)
        .fill(color(BASE));
    if let Some(error) = &state.error {
        panel = panel.child(
            label(error, 13.0, 500.0, ERROR)
                .key("workspace-error")
                .wrap_anywhere(),
        );
    }
    if state.workspace_tab != "changes" {
        let path_label = if state.workspace_path.is_empty() {
            "/".to_owned()
        } else {
            state.workspace_path.clone()
        };
        panel = panel.child(
            row()
                .key("workspace-path")
                .w_full()
                .center_y()
                .gap(8.0)
                .child(button(
                    "workspace-up",
                    "Up",
                    false,
                    !state.workspace_path.is_empty() && !state.workspace_busy,
                    State::up_dir,
                ))
                .child(
                    mono_label(path_label.as_str(), 12.5, 500.0, MUTED)
                        .grow(1.0)
                        .truncate(),
                ),
        );
        if let Some(root) = &state.workspace_root {
            panel = panel.child(
                label(root.as_str(), 11.0, 450.0, MUTED)
                    .key("workspace-root")
                    .truncate(),
            );
        }
    }
    let changes = state.workspace_tab == "changes";
    let (list, mut preview) = if changes {
        (
            workspace_changes(state, list_h),
            workspace_change_view(state),
        )
    } else {
        let compact = layout.workspace_width(state) < 570.0;
        (
            workspace_file_list(state, list_h),
            workspace_preview(state, compact),
        )
    };
    let apps = state.open_with_apps();
    let shown = if changes {
        state.workspace_change.clone()
    } else {
        state
            .workspace_image
            .clone()
            .or_else(|| state.workspace_page_path.clone())
            .or_else(|| {
                state
                    .workspace_preview
                    .as_ref()
                    .map(|(path, _)| path.clone())
            })
    };
    if state.open_with_menu
        && !apps.is_empty()
        && let Some(path) = shown
    {
        preview = preview.child(open_with_menu(state, path.as_str(), apps));
    }
    panel = panel.child(
        col()
            .key("workspace-body")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(10.0)
            .child(list)
            .child(
                el().key("workspace-divider")
                    .w_full()
                    .h(1.0)
                    .fill(color(RULE)),
            )
            .child(preview.key("workspace-preview-pane")),
    );
    if let Some(status) = &state.workspace_status {
        panel = panel.child(label(status.as_str(), 12.0, 450.0, MUTED).key("workspace-status"));
    }
    panel
}

/// How long ago something happened, in the largest unit that is not zero,
/// the way the web client words a card's age.
fn tasks_since(at_ms: i64, now_ms: i64) -> String {
    if at_ms <= 0 {
        return String::new();
    }
    let minutes = (now_ms - at_ms).div_euclid(60_000);
    if minutes < 1 {
        shared_word("gui.time.ago_now", "just now")
    } else if minutes < 60 {
        shared_fill("gui.time.ago_m", "{n}m ago", &[("n", &minutes.to_string())])
    } else if minutes < 60 * 24 {
        shared_fill(
            "gui.time.ago_h",
            "{n}h ago",
            &[("n", &(minutes / 60).to_string())],
        )
    } else {
        shared_fill(
            "gui.time.ago_d",
            "{n}d ago",
            &[("n", &(minutes / (60 * 24)).to_string())],
        )
    }
}

fn tasks_for(at_ms: i64, now_ms: i64) -> String {
    if at_ms <= 0 {
        return String::new();
    }
    let minutes = (now_ms - at_ms).div_euclid(60_000);
    if minutes < 1 {
        shared_word("gui.time.for_now", "<1m")
    } else if minutes < 60 {
        shared_fill("gui.time.for_m", "{n}m", &[("n", &minutes.to_string())])
    } else if minutes < 60 * 24 {
        shared_fill(
            "gui.time.for_h",
            "{n}h",
            &[("n", &(minutes / 60).to_string())],
        )
    } else {
        shared_fill(
            "gui.time.for_d",
            "{n}d",
            &[("n", &(minutes / (60 * 24)).to_string())],
        )
    }
}

/// A card's state and how long it has held: needs you 2m ago, running 1m 5s,
/// completed in 4m 0s, idle 3h ago.
fn task_words(card: &TaskBoardCard, now_ms: i64) -> (String, Tone) {
    match card.category.as_str() {
        "needs_you" => (
            crate::i18n::shared_fill(
                "gui.tasks.page.foot_needs_you",
                &[("t", &tasks_for(card.updated_at, now_ms))],
            ),
            GOLD,
        ),
        "running" => {
            let since = card.running_since_ms.unwrap_or(card.updated_at);
            let span = (now_ms - since).max(0) as u64;
            (
                crate::i18n::shared_fill(
                    "gui.tasks.page.foot_running",
                    &[("t", &crate::clock::duration_text(span))],
                ),
                GREEN,
            )
        }
        "completed" => {
            let span = (card.updated_at - card.created_at).max(0) as u64;
            (
                crate::i18n::shared_fill(
                    "gui.tasks.page.foot_completed",
                    &[("t", &crate::clock::duration_text(span))],
                ),
                MUTED,
            )
        }
        _ => (
            crate::i18n::shared_fill(
                "gui.tasks.page.foot_idle",
                &[("t", &tasks_for(card.updated_at, now_ms))],
            ),
            MUTED,
        ),
    }
}

/// The categories the task board draws, in the order the page gives them.
const TASK_CATEGORIES: [&str; 4] = ["needs_you", "running", "idle", "completed"];

/// How many cards of the board sit in each category.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct TaskCounts {
    needs_you: usize,
    running: usize,
    idle: usize,
    completed: usize,
}

impl TaskCounts {
    fn of(&self, category: &str) -> usize {
        match category {
            "needs_you" => self.needs_you,
            "running" => self.running,
            "idle" => self.idle,
            "completed" => self.completed,
            _ => 0,
        }
    }
}

/// The board's word for a category, in the reader's language.
fn task_category_word(category: &str) -> String {
    let key = match category {
        "needs_you" => "gui.tasks.page.col_needs_you",
        "running" => "gui.tasks.page.col_running",
        "idle" => "gui.tasks.page.col_idle",
        "completed" => "gui.tasks.page.col_completed",
        _ => return category.to_owned(),
    };
    crate::i18n::shared(key).unwrap_or_else(|| category.to_owned())
}

/// What a card or a row is called when it is read rather than seen: the Task
/// Group, where it stands, and the conversation it lives in.
fn task_card_label(card: &TaskBoardCard) -> String {
    let cat = task_category_word(&card.category);
    crate::i18n::shared_fill(
        "gui.tasks.page.card_label",
        &[
            ("title", card.title.as_str()),
            ("cat", cat.as_str()),
            ("conv", card.session_title.as_str()),
        ],
    )
}

fn task_mark(card: &TaskBoardCard) -> (El, Tone) {
    let ink = match card.category.as_str() {
        "needs_you" => AMBER,
        "running" => SKY,
        "idle" => MOSS,
        _ => FAINT,
    };
    let mark = if card.category == "running" {
        spinner(12.0, ink)
    } else {
        el().size(8.0, 8.0).radius(4.0).fill(color(ink))
    };
    (mark, ink)
}

fn task_counters(card: &TaskBoardCard) -> String {
    let events =
        crate::i18n::shared_fill("gui.tasks.page.events", &[("n", &card.events.to_string())]);
    let sub_agents = crate::i18n::shared_fill(
        "gui.tasks.page.sub_agents",
        &[("n", &card.sub_agents.to_string())],
    );
    dotted(&events, &sub_agents)
}

fn task_move_on_button(state: &State, card: &TaskBoardCard) -> El {
    let session = card.session_key.clone();
    let group = card.group_id.clone();
    let title = card.title.clone();
    let summary = card.summary.clone();
    let word =
        crate::i18n::shared("gui.tasks.board.move_on").unwrap_or_else(|| "Move on".to_owned());
    task_action_button(
        &format!("task-move-on-{}-{}", card.session_key, card.group_id),
        Some(&icons::ARROW_RIGHT_02),
        word.as_str(),
        !state.boards_busy,
        move |s: &mut State, _tx: &mut rune::Tx| s.hold_move_on(&session, &group, &title, &summary),
    )
}

/// The cards the board shows: the picked conversation's only, and completed
/// cards only while the switch asks for them. Newest first, the way every
/// column and section of the web page sorts its cards.
fn task_visible_cards<'a>(
    boards: &'a crate::protocol::TaskBoards,
    session: Option<&str>,
    show_completed: bool,
) -> Vec<&'a TaskBoardCard> {
    let mut cards: Vec<&TaskBoardCard> = boards
        .cards
        .iter()
        .filter(|card| session.is_none_or(|key| card.session_key == key))
        .filter(|card| show_completed || card.category != "completed")
        .collect();
    cards.sort_by(|left, right| right.updated_at.cmp(&left.updated_at));
    cards
}

fn task_in_category<'a>(cards: &[&'a TaskBoardCard], category: &str) -> Vec<&'a TaskBoardCard> {
    cards
        .iter()
        .copied()
        .filter(|card| card.category == category)
        .collect()
}

fn task_counts(cards: &[&TaskBoardCard]) -> TaskCounts {
    let mut counts = TaskCounts::default();
    for card in cards {
        match card.category.as_str() {
            "needs_you" => counts.needs_you += 1,
            "running" => counts.running += 1,
            "idle" => counts.idle += 1,
            "completed" => counts.completed += 1,
            _ => {}
        }
    }
    counts
}

/// The chip the list shows as picked: one the switch took away falls back to
/// All rather than leaving an empty list behind a hidden chip.
fn task_filter_at(filter: &str, show_completed: bool) -> &str {
    if filter == "completed" && !show_completed {
        "all"
    } else {
        filter
    }
}

/// The columns the board draws: completed only while the switch asks for it.
fn task_board_columns(show_completed: bool) -> Vec<&'static str> {
    TASK_CATEGORIES
        .iter()
        .copied()
        .filter(|category| show_completed || *category != "completed")
        .collect()
}

/// The list's chips: All, then each category the switch offers.
fn task_offered_filters(show_completed: bool) -> Vec<&'static str> {
    let mut filters = vec!["all"];
    filters.extend(task_board_columns(show_completed));
    filters
}

fn task_icon_button(
    key: &str,
    icon: &'static Icon,
    name: &str,
    enabled: bool,
    action: impl Fn(&mut State, &mut rune::Tx) + 'static,
) -> El {
    let control = row()
        .key(key)
        .role("button")
        .label(name)
        .focusable(enabled)
        .disabled(!enabled)
        .size(22.0, 22.0)
        .center()
        .radius(6.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(RAISED))
        .hover_border(color(FAINT))
        .hover_group()
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .child(glyph(icon, 11.0, MUTED).group_color(color(TEXT)))
        .help(name.to_owned());
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn answer_button(
    key: &str,
    word: &str,
    enabled: bool,
    action: impl Fn(&mut State, &mut rune::Tx) + 'static,
) -> El {
    let control = row()
        .key(key)
        .role("button")
        .label(word)
        .focusable(enabled)
        .disabled(!enabled)
        .py(3.0)
        .px(12.0)
        .center()
        .radius(8.0)
        .fill(color(AMBER))
        .border_sides([1.0; 4], color(AMBER))
        .hover_fill(color(AMBER_DP))
        .hover_border(color(AMBER_DP))
        .child(plain(word, 12.0, 450.0, INK_ON_AMBER).font(TextStyle::new(12.0, 450.0).lh(18.0)));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn task_action_button(
    key: &str,
    icon: Option<&'static Icon>,
    word: &str,
    enabled: bool,
    action: impl Fn(&mut State, &mut rune::Tx) + 'static,
) -> El {
    let mut control = row()
        .key(key)
        .role("button")
        .label(word)
        .focusable(enabled)
        .disabled(!enabled)
        .h(24.0)
        .px(8.0)
        .gap(5.0)
        .center_y()
        .radius(6.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH));
    if let Some(icon) = icon {
        control = control.child(glyph(icon, 12.0, MUTED));
    }
    control = control.child(
        label(word, 11.5, 600.0, TEXT)
            .min_w(0.0)
            .shrink()
            .truncate(),
    );
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn task_card(state: &State, card: &TaskBoardCard) -> El {
    let (words, ink) = task_words(card, crate::clock::now_ms() as i64);
    let open = state
        .board_cards_open
        .contains(&State::board_card_key(&card.session_key, &card.group_id));
    let fold_session = card.session_key.clone();
    let fold_group = card.group_id.clone();
    let label_text = task_card_label(card);
    let mut face = col()
        .key(format!("task-open-{}-{}", card.session_key, card.group_id))
        .role("button")
        .label(label_text.as_str())
        .expanded(open)
        .focusable(true)
        .w_full()
        .gap(4.0)
        .padding(12.0)
        .radius(9.0)
        .hover_fill(color(WASH))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(5.0)
                .child(glyph(&icons::BUBBLE_CHAT, 12.0, MUTED))
                .child(
                    label(card.session_title.as_str(), 11.0, 450.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                ),
        )
        .child(
            label(card.title.as_str(), 14.0, 620.0, TEXT)
                .w_full()
                .wrap_anywhere(),
        )
        .on_press(move |s: &mut State| s.toggle_board_card(&fold_session, &fold_group));
    if !card.summary.is_empty() {
        face = face.child(
            label(card.summary.as_str(), 12.5, 450.0, MUTED)
                .w_full()
                .wrap_anywhere(),
        );
    }
    let (mark, _) = task_mark(card);
    let foot = row()
        .key(format!("task-foot-{}-{}", card.session_key, card.group_id))
        .w_full()
        .center_y()
        .justify_between()
        .flex_wrap()
        .gap(8.0)
        .px(12.0)
        .pb(12.0)
        .child(
            row()
                .gap(6.0)
                .center_y()
                .child(mark)
                .child(label(words.as_str(), 11.5, 600.0, ink)),
        )
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(label(task_counters(card).as_str(), 11.0, 450.0, MUTED))
                .child(task_move_on_button(state, card)),
        );
    let mut panel = col()
        .key(format!("task-card-{}-{}", card.session_key, card.group_id))
        .w_full()
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear())
        .child(face)
        .child(foot);
    if open {
        panel = panel.child(task_card_thread(state, card, false, false));
    }
    panel
}

fn task_card_row(state: &State, card: &TaskBoardCard) -> El {
    let (words, ink) = task_words(card, crate::clock::now_ms() as i64);
    let open = state
        .board_cards_open
        .contains(&State::board_card_key(&card.session_key, &card.group_id));
    let fold_session = card.session_key.clone();
    let fold_group = card.group_id.clone();
    let label_text = task_card_label(card);
    let mut body = col().grow(1.0).min_w(0.0).gap(2.0).child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(
                label(card.title.as_str(), 13.5, 620.0, TEXT)
                    .grow(1.0)
                    .truncate(),
            )
            .child(label(card.session_title.as_str(), 11.5, 450.0, MUTED).truncate()),
    );
    if !card.summary.is_empty() {
        body = body.child(
            label(card.summary.as_str(), 12.5, 450.0, MUTED)
                .w_full()
                .truncate(),
        );
    }
    let (mark, _) = task_mark(card);
    let face = row()
        .key(format!("task-open-{}-{}", card.session_key, card.group_id))
        .role("button")
        .label(label_text.as_str())
        .expanded(open)
        .focusable(true)
        .grow(1.0)
        .min_w(0.0)
        .gap(10.0)
        .center_y()
        .px(12.0)
        .py(10.0)
        .radius(8.0)
        .hover_fill(color(WASH))
        .child(mark)
        .child(body)
        .child(
            row()
                .gap(12.0)
                .center_y()
                .child(label(words.as_str(), 11.5, 500.0, ink))
                .child(label(task_counters(card).as_str(), 11.0, 450.0, MUTED)),
        )
        .on_press(move |s: &mut State| s.toggle_board_card(&fold_session, &fold_group));
    let mut panel = col()
        .key(format!(
            "task-board-row-{}-{}",
            card.session_key, card.group_id
        ))
        .w_full()
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear())
        .child(
            row()
                .w_full()
                .center_y()
                .gap(4.0)
                .child(face)
                .child(task_move_on_button(state, card)),
        );
    if open {
        panel = panel.child(task_card_thread(state, card, false, false));
    }
    panel
}

/// The card unfolded: the events of its group in time order, the questions
/// the last of them waits on each with the button that sets that one aside,
/// and the group's own writes: completed or reopened, ignored, answered.
fn board_step_state(state: &State, card: &TaskBoardCard, step: &TaskStepRow) -> String {
    let find = |kind: &str, id: &str| {
        state
            .thread_rows(&card.session_key)
            .iter()
            .find(|row| row.kind == kind && row.id == id)
    };
    let mut statuses: Vec<&str> = Vec::new();
    let mut push_link = |kind: &str, id: &str| {
        if let Some(row) = find(kind, id) {
            statuses.push(row.status.as_str());
        }
    };
    for link in &step.tasks {
        push_link(&link.kind, &link.id);
        if link.kind == "dag"
            && let Some(board) = state.task_boards.get(&card.session_key)
        {
            for (child, parent) in &board.lineage {
                if parent == &link.id {
                    push_link("dag", child);
                }
            }
        }
    }
    if statuses.iter().any(|status| *status == "running") {
        "run".to_owned()
    } else if statuses
        .iter()
        .any(|status| matches!(*status, "failed" | "interrupted"))
    {
        "error".to_owned()
    } else {
        "ok".to_owned()
    }
}

fn step_time_text(at: &str) -> String {
    let Some(when) = crate::clock::parse(at) else {
        return at.trim().to_owned();
    };
    let hm = format!("{:02}:{:02}", when.hour, when.minute);
    if when.same_day(&crate::clock::now()) {
        hm
    } else {
        format!("{:02}-{:02} {hm}", when.month, when.day)
    }
}

fn task_card_thread(state: &State, card: &TaskBoardCard, desk: bool, folded: bool) -> El {
    let mut thread = col()
        .key(format!(
            "task-thread-{}-{}",
            card.session_key, card.group_id
        ))
        .w_full()
        .gap(4.0)
        .padding(8.0)
        .radius(6.0)
        .fill(color(BASE))
        .transition(appear());
    let Some(group) = state.board_group(&card.session_key, &card.group_id) else {
        return thread.child(label(
            "This card's board has not come yet.",
            11.5,
            450.0,
            MUTED,
        ));
    };
    if group.steps.is_empty() {
        thread = thread.child(label("This group has no events yet.", 11.5, 450.0, MUTED));
    }
    let asking = group.status == "needs_you";
    for (index, step) in group.steps.iter().enumerate() {
        let last = index + 1 == group.steps.len();
        let asks = asking && last;
        let reveal_session = card.session_key.clone();
        let reveal_group = card.group_id.clone();
        let reveal_step = step.id.clone();
        let state_word = board_step_state(state, card, step);
        let mark = match state_word.as_str() {
            "run" => {
                let ring = el()
                    .size(14.0, 14.0)
                    .radius(7.0)
                    .border_sides([1.8, 1.8, 0.0, 1.8], color(SKY));
                if motion_allowed() {
                    ring.looping(LoopSpec::rotation(1.1))
                } else {
                    ring
                }
            }
            "error" => el()
                .size(14.0, 14.0)
                .radius(7.0)
                .center()
                .fill(color(MUTED))
                .child(label("!", 10.0, 700.0, INK_ON_ACCENT)),
            _ => el()
                .size(14.0, 14.0)
                .radius(7.0)
                .center()
                .fill(color(GREEN))
                .child(glyph(&icons::TICK_02, 9.0, INK_ON_ACCENT)),
        };
        let state_text = match state_word.as_str() {
            "run" => shared_word("gui.tasks.running", "Running"),
            "error" => shared_word("gui.tasks.st_failed", "Failed"),
            _ => shared_word("gui.tasks.st_completed", "Completed"),
        };
        let mut text_col = col()
            .key(format!("task-step-{}-{}", card.group_id, step.id))
            .role("button")
            .label(format!("{state_text} {}", step.title))
            .focusable(true)
            .grow(1.0)
            .min_w(0.0)
            .gap(2.0)
            .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                s.reveal_task_step(&reveal_session, &reveal_group, &reveal_step, tx)
            })
            .child(
                label(step.title.as_str(), 12.5, 450.0, TEXT)
                    .font(TextStyle::new(12.5, 450.0).lh(18.0))
                    .wrap_anywhere(),
            );
        if asks && !step.summary.is_empty() {
            text_col = text_col.child(
                label(step.summary.as_str(), 12.0, 450.0, TEXT)
                    .font(TextStyle::new(12.0, 450.0).lh(18.0))
                    .w_full()
                    .padding(5.0)
                    .px(8.0)
                    .radius(6.0)
                    .fill(color(PAPER).mix(color(AMBER), 0.08))
                    .wrap_anywhere()
                    .max_lines(5),
            );
        }
        let step_time = step_time_text(&step.turn_at);
        let mut step_row = row()
            .key(format!("task-step-row-{}-{}", card.group_id, step.id))
            .w_full()
            .items_start()
            .gap(8.0)
            .pt(4.0)
            .child(mark)
            .child(text_col);
        if !step_time.is_empty() {
            step_row = step_row.child(mono_label(step_time.as_str(), 10.5, 450.0, FAINT).pt(4.0));
        }
        if !folded {
            thread = thread.child(step_row);
            if desk {
                thread = thread.child(task_desk::links(state, step));
            }
        }
        if !asks {
            continue;
        }
        if step.questions.is_empty() {
            continue;
        }
        let questions_label = crate::i18n::shared("gui.tasks.board.questions").unwrap_or_default();
        let mut question_list = col()
            .key(format!("task-questions-{}-{}", card.group_id, step.id))
            .role("list")
            .label(questions_label)
            .w_full()
            .gap(6.0)
            .mb(8.0);
        for (number, question) in step.questions.iter().enumerate() {
            let session = card.session_key.clone();
            let group_id = card.group_id.clone();
            let step_id = step.id.clone();
            let question = question.clone();
            let name = crate::i18n::shared_fill(
                "gui.tasks.board.ignore_question",
                &[("n", &(number + 1).to_string())],
            );
            let number_prefix = format!("{}. ", number + 1);
            let text = format!("{number_prefix}{question}");
            let span = rune::Span::new(0, number_prefix.len()).color(color(MUTED));
            question_list = question_list.child(
                row()
                    .key(format!("task-question-{}-{}", card.group_id, number))
                    .role("listitem")
                    .w_full()
                    .items_start()
                    .gap(8.0)
                    .py(7.0)
                    .pl(10.0)
                    .pr(8.0)
                    .radius(8.0)
                    .border_sides([1.0; 4], color(LINE).mix(color(AMBER), 0.45))
                    .fill(color(PAPER).mix(color(AMBER), 0.06))
                    .child(
                        rune::rich(text, vec![span])
                            .font(TextStyle::new(12.5, 450.0).lh(18.75))
                            .color(color(TEXT))
                            .grow(1.0)
                            .min_w(0.0)
                            .wrap_anywhere(),
                    )
                    .child(task_icon_button(
                        &format!("task-question-ignore-{}-{}", card.group_id, number),
                        &icons::CLOSE,
                        name.as_str(),
                        !state.task_board_busy,
                        move |s: &mut State, _tx: &mut rune::Tx| {
                            s.ignore_task_question(&session, &group_id, &step_id, &question)
                        },
                    )),
            );
        }
        thread = thread.child(question_list);
    }
    let toggle_session = card.session_key.clone();
    let toggle_group = card.group_id.clone();
    let reopen = group.status == "completed";
    let toggle_word = crate::i18n::shared(if reopen {
        "gui.tasks.board.reopen"
    } else {
        "gui.tasks.board.mark_completed"
    })
    .unwrap_or_default();
    let mut actions = row().w_full().gap(8.0).center_y().child(task_action_button(
        &format!("task-toggle-{}-{}", card.session_key, card.group_id),
        Some(if reopen {
            &icons::ARROW_TURN_BACKWARD
        } else {
            &icons::TICK_02
        }),
        toggle_word.as_str(),
        !state.boards_busy,
        move |s: &mut State, _tx: &mut rune::Tx| {
            s.set_group_status(&toggle_session, &toggle_group, !reopen)
        },
    ));
    if folded {
        actions = row().w_full().gap(8.).center_y();
    } else if desk {
        actions = actions.flex_wrap().child(task_move_on_button(state, card));
    }
    if asking {
        let questions = group
            .steps
            .last()
            .map(|step| step.questions.len())
            .unwrap_or(0);
        if questions == 0 {
            let ignore_session = card.session_key.clone();
            let ignore_group = card.group_id.clone();
            let word = crate::i18n::shared("gui.tasks.board.ignore").unwrap_or_default();
            actions = actions.child(task_icon_button(
                &format!("task-group-ignore-{}-{}", card.session_key, card.group_id),
                &icons::CLOSE,
                word.as_str(),
                !state.boards_busy,
                move |s: &mut State, _tx: &mut rune::Tx| {
                    s.set_group_status(&ignore_session, &ignore_group, false)
                },
            ));
        }
        let answer_session = card.session_key.clone();
        let answer_group = card.group_id.clone();
        let word = crate::i18n::shared("gui.tasks.board.answer").unwrap_or_default();
        actions = actions.child(answer_button(
            &format!("task-answer-{}-{}", card.session_key, card.group_id),
            word.as_str(),
            true,
            move |s: &mut State, tx: &mut rune::Tx| {
                s.answer_task_group(&answer_session, &answer_group, tx)
            },
        ));
    }
    thread.child(actions)
}

/// How long a task ran, or has been running so far.
fn task_duration(row: &TaskRow) -> String {
    let Some(started) = row.started_at else {
        return String::new();
    };
    let ended = match row.ended_at {
        Some(ended) => ended,
        None if row.status == "running" => clock::now_ms() as i64,
        None => return String::new(),
    };
    clock::duration_text(ended.saturating_sub(started).max(0) as u64)
}

fn task_status_word(status: &str) -> String {
    let key = match status {
        "running" => "gui.tasks.running",
        "completed" => "gui.tasks.st_completed",
        "failed" => "gui.tasks.st_failed",
        "interrupted" => "gui.tasks.st_interrupted",
        "cancelled" => "gui.tasks.st_cancelled",
        _ => return task_state_word(status),
    };
    crate::i18n::shared(key).unwrap_or_else(|| task_state_word(status))
}

fn task_row_counts(row: &TaskRow) -> crate::protocol::TaskCounts {
    if row.counts.total > 0 {
        return row.counts.clone();
    }
    let mut counts = crate::protocol::TaskCounts::default();
    counts.total = row.nodes.len() as u64;
    for node in &row.nodes {
        match node.status.as_str() {
            "pending" => counts.pending += 1,
            "running" => counts.running += 1,
            "completed" => counts.completed += 1,
            "failed" => counts.failed += 1,
            "skipped" => counts.skipped += 1,
            "cancelled" => counts.cancelled += 1,
            "interrupted" => counts.interrupted += 1,
            "exception" => counts.exception += 1,
            "not_executed" => counts.not_executed += 1,
            "carried" => counts.carried += 1,
            _ => {}
        }
    }
    counts
}

fn task_step_line(row: &TaskRow) -> String {
    let counts = task_row_counts(row);
    if counts.total <= 1 {
        return String::new();
    }
    let step_count = |key: &str, name: &str, value: u64| {
        crate::i18n::shared_fill(key, &[(name, &value.to_string())])
    };
    if row.status == "running" {
        return crate::i18n::shared_fill(
            "gui.tasks.step",
            &[
                ("i", &(counts.completed + 1).to_string()),
                ("n", &counts.total.to_string()),
            ],
        );
    }
    if row.status == "completed" {
        if counts.not_executed == 0 {
            return step_count("gui.tasks.step_all_done", "n", counts.total);
        }
        let done = step_count("gui.tasks.step_done", "n", counts.completed);
        let left = step_count("gui.tasks.step_not_executed", "n", counts.not_executed);
        return format!("{done} \u{b7} {left}");
    }
    if row.status == "interrupted" {
        return crate::i18n::shared_fill(
            "gui.tasks.step_stopped",
            &[
                ("d", &counts.completed.to_string()),
                ("k", &(counts.completed + 1).to_string()),
            ],
        );
    }
    let mut parts: Vec<String> = Vec::new();
    if counts.completed > 0 {
        parts.push(step_count("gui.tasks.step_done", "n", counts.completed));
    }
    if counts.failed > 0 {
        parts.push(step_count("gui.tasks.step_failed", "n", counts.failed));
    }
    if counts.skipped > 0 {
        parts.push(step_count("gui.tasks.step_skipped", "n", counts.skipped));
    }
    if counts.not_executed > 0 {
        parts.push(step_count(
            "gui.tasks.step_not_executed",
            "n",
            counts.not_executed,
        ));
    }
    if counts.carried > 0 {
        parts.push(step_count("gui.tasks.step_carried", "n", counts.carried));
    }
    parts.join(" \u{b7} ")
}

fn task_product_text(row: &TaskRow) -> String {
    let files: usize = row.nodes.iter().map(|node| node.files.len()).sum();
    if files == 0 {
        return String::new();
    }
    if files == 1 {
        crate::i18n::shared_fill("gui.tasks.files_1", &[("n", "1")])
    } else {
        crate::i18n::shared_fill("gui.tasks.files_n", &[("n", &files.to_string())])
    }
}

fn task_row_line(row: &TaskRow) -> String {
    let duration = task_duration(row);
    let step = if row.status == "running" {
        task_step_line(row)
    } else {
        String::new()
    };
    let products = task_product_text(row);
    [duration, step, products]
        .into_iter()
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join(" \u{b7} ")
}

const TASK_DOT_PULSE: &[Beat] = &[
    Beat::new(0.0).opacity(1.0).scale(1.0),
    Beat::new(0.9)
        .opacity(0.3)
        .scale(0.75)
        .easing(Easing::EASE_IN_OUT),
    Beat::new(1.8).opacity(1.0).scale(1.0),
];

fn task_list_tag(key: &str, word: &str) -> El {
    label(word, 10.0, 450.0, MUTED)
        .key(key.to_owned())
        .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
        .px(6.0)
        .py(1.0)
        .radius(5.0)
        .fill(color(RAISED))
        .shrink()
}

/// One delegated task of the conversation: what it is, where it stands, and
/// the way into its steps.
fn task_row_card(state: &State, task: &TaskRow, graph_column: bool) -> El {
    let title = task
        .task_summary
        .clone()
        .filter(|summary| !summary.is_empty())
        .unwrap_or_else(|| task.id.clone());
    let failed = matches!(task.status.as_str(), "failed" | "interrupted");
    let is_graph = task.kind == "dag" && task.nodes.len() > 1;
    let dot_ink = match task.status.as_str() {
        "running" => GREEN,
        "failed" | "interrupted" => MUTED,
        _ => FAINT,
    };
    let mut dot = el().size(6.0, 6.0).radius(3.0).fill(color(dot_ink)).mt(5.0);
    if task.status == "running" && motion_allowed() {
        dot = dot.looping(LoopSpec::sequence(
            Sequence::new(TASK_DOT_PULSE).repeating(),
        ));
    }
    let mut title_line = rune::row().w_full().min_w(0.0).center_y().gap(8.0).child(
        label(title.as_str(), 12.0, 450.0, TEXT)
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
    );
    if failed {
        title_line = title_line.child(task_list_tag(&format!("task-error-{}", task.id), "error"));
    }
    if is_graph {
        let word = shared_word("gui.tasks.graph_tag", "Graph");
        title_line = title_line.child(task_list_tag(
            &format!("task-graph-{}", task.id),
            word.as_str(),
        ));
    } else if failed && graph_column {
        let word = shared_word("gui.tasks.graph_tag", "Graph");
        title_line = title_line.child(
            task_list_tag(&format!("task-graph-slot-{}", task.id), word.as_str()).opacity(0.0),
        );
    }
    let line = task_row_line(task);
    let mut body = col().grow(1.0).min_w(0.0).gap(2.0).child(title_line);
    if !line.is_empty() {
        let ink = if failed { MUTED } else { FAINT };
        body = body.child(
            label(line.as_str(), 10.5, 450.0, ink)
                .font(TextStyle::new(10.5, 450.0).mono().lh(15.0))
                .truncate(),
        );
    }
    let open = state.desk_panes.iter().any(|pane| {
        pane.kind == DeskPaneKind::Task && pane.path == format!("{}:{}", task.kind, task.id)
    });
    let kind = task.kind.clone();
    let id = task.id.clone();
    let mut card = rune::row()
        .key(format!("task-open-{id}"))
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .w_full()
        .min_h(44.0)
        .items_start()
        .gap(9.0)
        .pt(6.0)
        .pb(6.0)
        .px(10.0)
        .fill(if open {
            color(PANEL)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(PANEL))
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(dot)
        .child(body)
        .on_press(move |s: &mut State| s.open_task(&kind, &id));
    if open {
        card = card.current(rune::Current::True);
    }
    card
}

/// The work of the open conversation: every task it delegated, newest first,
/// split into the ones still running and the ones already finished.
fn task_rows_list(state: &State, tasks: &[&TaskRow]) -> El {
    let mut list = col().key("task-rows").w_full().gap(1.);
    if tasks.is_empty() {
        return list.child(
            desk_empty(
                &icons::BOT,
                &shared_word("gui.ws.tasks_none", "No tasks yet"),
            )
            .key("task-rows-empty"),
        );
    }
    let graph_column = tasks.iter().any(|r| r.kind == "dag" && r.nodes.len() > 1);
    for (key, label_key, fallback, running) in [
        ("task-group-running", "gui.tasks.running", "Running", true),
        ("task-group-settled", "gui.tasks.settled", "Finished", false),
    ] {
        let rows: Vec<&TaskRow> = tasks
            .iter()
            .copied()
            .filter(|row| (row.status == "running") == running)
            .collect();
        if rows.is_empty() {
            continue;
        }
        let title = shared_word(label_key, fallback).to_uppercase();
        list = list.child(
            label(title.as_str(), 9.5, 500.0, FAINT)
                .font(TextStyle::new(9.5, 500.0).mono().lh(13.3).tracking(0.57))
                .pt(8.0)
                .pb(4.0)
                .px(11.0)
                .key(key),
        );
        for row in rows {
            list = list.child(task_row_card(state, row, graph_column));
        }
    }
    list
}

const FORK_NODE_W: f32 = 196.0;
const FORK_NODE_H: f32 = 78.0;
const FORK_GAP_X: f32 = 14.0;
const FORK_GAP_Y: f32 = 44.0;
const FORK_PAD: f32 = 12.0;
/// The room a lane's frame keeps around the steps it holds.
const FORK_LANE_PAD: f32 = 11.0;

/// The word a step's state is called by, in the reader's language.
fn task_state_word(status: &str) -> String {
    let key = match status {
        "pending" => "gui.tasks.node_st_pending",
        "running" => "gui.tasks.node_st_running",
        "completed" => "gui.tasks.node_st_completed",
        "failed" => "gui.tasks.node_st_failed",
        "skipped" => "gui.tasks.node_st_skipped",
        "cancelled" => "gui.tasks.node_st_cancelled",
        "interrupted" => "gui.tasks.node_st_interrupted",
        "exception" => "gui.tasks.node_st_exception",
        "not_executed" => "gui.tasks.node_st_not_executed",
        "carried" => "gui.tasks.node_st_carried",
        _ => return status.to_owned(),
    };
    crate::i18n::shared(key).unwrap_or_else(|| status.to_owned())
}

/// How long a step ran, or has been running so far.
fn step_duration(node: &TaskNode) -> String {
    let Some(started) = node.started_at else {
        return String::new();
    };
    let ended = match node.ended_at {
        Some(ended) => ended,
        None if node.status == "running" => clock::now_ms() as i64,
        None => return String::new(),
    };
    clock::duration_text(ended.saturating_sub(started).max(0) as u64)
}

fn fork_at(positions: &[(String, f32, f32)], name: &str) -> Option<(f32, f32)> {
    positions
        .iter()
        .find(|(node, _, _)| node == name)
        .map(|(_, x, y)| (*x, *y))
}

/// The steps that share one handle share one conversation, and so one lane
/// of the board. A lane needs more than one step to be worth a frame.
fn task_fork_lanes(
    task: &TaskRow,
    positions: &[(String, f32, f32)],
) -> Vec<(String, f32, f32, f32, f32)> {
    let mut groups: Vec<(String, String, Vec<&TaskNode>)> = Vec::new();
    for node in &task.nodes {
        let Some(instance) = node.instance.as_ref().filter(|one| !one.is_empty()) else {
            continue;
        };
        let key = format!("{}@{}", node.agent, instance);
        match groups.iter_mut().find(|(name, _, _)| name == &key) {
            Some((_, _, members)) => members.push(node),
            None => groups.push((key, instance.clone(), vec![node])),
        }
    }
    let template = crate::i18n::shared("gui.tasks.lane")
        .unwrap_or_else(|| "@{instance}, same session".to_owned());
    let mut lanes = Vec::new();
    for (_, instance, members) in groups {
        if members.len() < 2 {
            continue;
        }
        let points: Vec<(f32, f32)> = members
            .iter()
            .filter_map(|member| fork_at(positions, &member.node_id))
            .collect();
        if points.len() < 2 {
            continue;
        }
        let min_x = points.iter().map(|point| point.0).fold(f32::MAX, f32::min);
        let min_y = points.iter().map(|point| point.1).fold(f32::MAX, f32::min);
        let max_x = points.iter().map(|point| point.0).fold(f32::MIN, f32::max);
        let max_y = points.iter().map(|point| point.1).fold(f32::MIN, f32::max);
        let x = min_x - FORK_LANE_PAD;
        let y = min_y - FORK_LANE_PAD;
        let w = max_x + FORK_NODE_W + FORK_LANE_PAD - x;
        let h = max_y + FORK_NODE_H + FORK_LANE_PAD - y;
        lanes.push((template.replace("{instance}", &instance), x, y, w, h));
    }
    lanes
}

/// The board of a task's steps: the steps in the layers they belong to, the
/// lines that say which step waits for which, and a frame around the steps
/// that share one handle.
fn task_fork_graph(
    task: &TaskRow,
    pane_id: u64,
    selected: Option<&str>,
    layout: task_layout::Layout,
    solo: bool,
) -> El {
    let task_layout::Layout {
        positions,
        size: [width, height],
        edges,
    } = layout;
    let mut area = col().key("task-fork-graph").w(width).h(height);
    for (name, x, y, w, h) in task_fork_lanes(task, &positions) {
        area = area.child(
            el().absolute(x, y)
                .w(w)
                .h(h)
                .radius(15.0)
                .fill(color(INK).mix(color(SKY), 0.06))
                .border_sides([1.0; 4], color(SKY).alpha(0.45))
                .border_dash(3.0, 3.0),
        );
        area = area.child(
            row()
                .absolute(x + 13.0, y - 9.0)
                .h(14.0)
                .px(6.0)
                .center_y()
                .fill(color(INK))
                .child(
                    text(name)
                        .font(TextStyle::new(9.5, 500.0).mono().lh(14.0))
                        .color(color(SKY)),
                ),
        );
    }
    let mut shape = rune::Shape::new();
    for mut edge in edges {
        let flowed = task.nodes[edge.from].status == "completed";
        let line = if flowed {
            color(LINE_SOFT)
        } else {
            color(FAINT).alpha(0.6)
        };
        let tip = if flowed {
            color(LINE_SOFT)
        } else {
            color(FAINT).alpha(0.75)
        };
        let end = edge.points.last_mut().unwrap();
        end[1] -= 5.;
        let [x, y] = *end;
        let mut route = vec![edge.points[0]];
        for hop in edge.points.windows(2) {
            if hop[0][0] == hop[1][0] {
                route.push(hop[1]);
            } else {
                route.extend(dag_vertical_points(hop[0], hop[1]).into_iter().skip(1));
            }
        }
        shape = shape.stroke(route, 1.4, line).stroke(
            vec![[x - 3., y - 3.5], [x, y + 1.], [x + 3., y - 3.5]],
            1.4,
            tip,
        );
    }
    area = area.child(el().absolute(0.0, 0.0).w(width).h(height).shape(shape));
    for node in &task.nodes {
        let Some((x, y)) = fork_at(&positions, &node.node_id) else {
            continue;
        };
        area = area.child(
            task_fork_card(pane_id, node, selected == Some(node.node_id.as_str()), solo)
                .absolute(x, y),
        );
    }
    area
}

fn task_node_cluster(node: &TaskNode) -> El {
    let ink = match node.status.as_str() {
        "completed" => GREEN,
        "running" => AMBER_DP,
        "failed" => MUTED,
        _ => FAINT,
    };
    let duration = step_duration(node);
    let mut cluster = row().gap(4.0).center_y();
    match node.status.as_str() {
        "completed" => {
            cluster = cluster.child(glyph(&icons::TICK_02, 11.0, ink));
            if !duration.is_empty() {
                cluster = cluster.child(
                    text(duration)
                        .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
                        .color(color(ink)),
                );
            }
        }
        "running" => {
            let spin = glyph(&icons::LOADING, 11.0, ink);
            cluster = cluster.child(if motion_allowed() {
                spin.looping(LoopSpec::rotation(1.5))
            } else {
                spin
            });
            if !duration.is_empty() {
                cluster = cluster.child(
                    text(duration)
                        .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
                        .color(color(ink)),
                );
            }
        }
        "failed" => {
            let mut said = task_state_word("failed");
            if !duration.is_empty() {
                said.push(' ');
                said.push_str(&duration);
            }
            cluster = cluster.child(
                text(said)
                    .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
                    .color(color(ink)),
            );
        }
        "not_executed" => {
            cluster = cluster.child(glyph(&icons::NOT_EXECUTED, 11.0, ink)).child(
                text(task_state_word("not_executed"))
                    .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
                    .color(color(ink)),
            );
        }
        status => {
            cluster = cluster.child(
                text(task_state_word(status))
                    .font(TextStyle::new(10.0, 450.0).mono().lh(14.0))
                    .color(color(ink)),
            );
        }
    }
    cluster
}

fn task_fork_card(pane_id: u64, node: &TaskNode, selected: bool, solo: bool) -> El {
    let title = node
        .node_summary
        .clone()
        .filter(|summary| !summary.is_empty())
        .unwrap_or_else(|| node.node_id.clone());
    let running = node.status == "running";
    let border = if selected {
        color(FOCUS_WARM)
    } else if running {
        color(LINE).mix(color(AMBER), 0.55)
    } else {
        color(LINE)
    };
    let mut card = col()
        .key(format!("task-step-{pane_id}-{}", node.node_id))
        .role("button")
        .label(title.as_str())
        .help(title.clone())
        .focusable(true)
        .focus_ring(1.0, -2.0, color(FOCUS_WARM))
        .w(FORK_NODE_W)
        .h(FORK_NODE_H)
        .px(14.0)
        .py(11.0)
        .gap(4.0)
        .radius(10.0)
        .fill(color(INK))
        .border_sides([1.0; 4], border)
        .opacity(match node.status.as_str() {
            "pending" => 0.62,
            "skipped" => 0.45,
            "not_executed" => 0.5,
            _ => 1.0,
        });
    match node.status.as_str() {
        "pending" | "skipped" => card = card.border_dash(3.0, 3.0),
        "not_executed" => card = card.border_dash(1.0, 2.0),
        _ => {}
    }
    card = card.on_press({
        let name = node.node_id.clone();
        move |s: &mut State| s.desk_pick_task_node(pane_id, Some(&name))
    });
    if running {
        card = card.box_shadow(rune::Shadow {
            inset: true,
            ..shadow(0.0, 0.0, 2.0, color(AMBER).alpha(0.16))
        });
    } else {
        let curve = Curve::tween(if motion_allowed() { 0.16 } else { 0.0 }, Easing::EASE);
        card = card.hover_border(color(FAINT)).hover_motion(curve, curve);
    }
    let left_out = node.status == "not_executed";
    card = card.child(
        text(title)
            .font(TextStyle::new(13.0, if selected { 600. } else { 500. }).lh(18.0))
            .color(color(TEXT))
            .max_lines(2)
            .h(36.0)
            .wrap_anywhere()
            .pr(if left_out { 78.0 } else { 46.0 }),
    );
    let mut line = row().w_full().min_w(0.0).gap(6.0).center_y();
    if !node.agent.trim().is_empty() {
        line = line.child(
            text(node.agent.clone())
                .font(TextStyle::new(12.0, 450.0).lh(16.0))
                .color(color(TEXT_3))
                .shrink()
                .truncate(),
        );
    }
    if let Some(instance) = node
        .instance
        .as_deref()
        .filter(|instance| !instance.is_empty())
    {
        line = line.child(
            text(format!("@{instance}"))
                .font(TextStyle::new(10.5, 450.0).mono().lh(14.0))
                .color(color(SKY))
                .shrink()
                .truncate(),
        );
    }
    if solo && let Some(tools) = node.tool_call_count.filter(|count| *count > 0) {
        line = line.child(
            text(crate::i18n::shared_fill(
                "gui.tasks.tools_n",
                &[("n", &tools.to_string())],
            ))
            .font(TextStyle::new(9.5, 450.0).mono().lh(13.0))
            .color(color(FAINT))
            .px(5.0)
            .py(1.0)
            .radius(5.0)
            .border_sides([1.0; 4], color(LINE))
            .shrink(),
        );
    }
    if let Some(routes) = node.selected_routes.as_ref() {
        let said = if routes.is_empty() {
            shared_word("gui.tasks.node_sel_none", "(none)")
        } else {
            routes.join(", ")
        };
        line = line.child(
            text(format!("\u{2192} {said}"))
                .font(TextStyle::new(10.5, 450.0).mono().lh(14.0))
                .color(color(GREEN))
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    }
    card.child(line)
        .child(task_node_cluster(node).pin(None, Some(9.0), Some(8.0), None))
}

/// One segment of the Board / List picker.
fn task_seg_button(
    key: &str,
    icon: &'static Icon,
    word_key: &str,
    selected: bool,
    view: TaskBoardView,
) -> El {
    let word = crate::i18n::shared(word_key).unwrap_or_default();
    let ink = if selected { TEXT } else { MUTED };
    row()
        .key(key)
        .role("button")
        .label(word.as_str())
        .checked(selected)
        .focusable(true)
        .h(28.0)
        .px(10.0)
        .gap(5.0)
        .center_y()
        .radius(CTL_R)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .hover_fill(color(WASH))
        .child(glyph(icon, 14.0, ink))
        .child(label(word.as_str(), 12.5, 600.0, ink))
        .on_press(move |s: &mut State| s.set_task_board_view(view))
}

/// The switch that asks the host for completed groups too, with the count of
/// completed groups the host holds whether or not they are on screen.
fn task_completed_switch(state: &State, completed_count: u64) -> El {
    let on = state.tasks_show_completed;
    let text = crate::i18n::shared_fill(
        "gui.tasks.page.show_completed",
        &[("n", &completed_count.to_string())],
    );
    let track = row()
        .w(28.0)
        .h(16.0)
        .px(2.0)
        .radius(8.0)
        .fill(color(if on { GOLD } else { RULE }));
    let track = if on {
        track.justify_end()
    } else {
        track.justify_start()
    };
    let track = track.child(el().size(12.0, 12.0).radius(6.0).fill(color(BASE)));
    row()
        .key("tasks-show-completed")
        .role("switch")
        .label(text.as_str())
        .checked(on)
        .focusable(true)
        .gap(7.0)
        .center_y()
        .child(track)
        .child(label(text.as_str(), 12.5, 500.0, MUTED))
        .on_press(State::toggle_tasks_show_completed)
}

/// One option of the conversation picker.
fn task_session_option(
    key: &str,
    title: &str,
    selected: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    row()
        .key(key)
        .role("option")
        .label(title)
        .checked(selected)
        .focusable(true)
        .w_full()
        .h(26.0)
        .px(8.0)
        .gap(6.0)
        .center_y()
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(label(title, 12.5, 500.0, TEXT).grow(1.0).truncate())
        .child(if selected {
            glyph(&icons::TICK, 12.0, GOLD)
        } else {
            el().size(12.0, 12.0)
        })
        .on_press(action)
}

/// The conversation picker over the board: a combobox that opens the list of
/// conversations the cards span, the way the web page's select does.
fn task_session_picker(state: &State, sessions: &[(String, String)]) -> El {
    let name = crate::i18n::shared("gui.tasks.page.conversation").unwrap_or_default();
    let all_word = crate::i18n::shared("gui.tasks.page.all_conversations").unwrap_or_default();
    let current_label = state
        .tasks_session_filter
        .as_ref()
        .and_then(|key| {
            sessions
                .iter()
                .find(|(session, _)| session == key)
                .map(|(_, title)| title.clone())
        })
        .unwrap_or_else(|| all_word.clone());
    let trigger = row()
        .key("task-session-select")
        .role("combobox")
        .label(name.as_str())
        .a11y_value(current_label.as_str())
        .expanded(state.tasks_session_menu_open)
        .has_popup(HasPopup::Listbox)
        .owns("task-session-menu")
        .focusable(true)
        .h(30.0)
        .min_w(140.0)
        .max_w(220.0)
        .px(9.0)
        .gap(6.0)
        .center_y()
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH))
        .child(
            label(current_label.as_str(), 12.5, 600.0, TEXT)
                .grow(1.0)
                .truncate(),
        )
        .child(glyph(&icons::CHEVRON_DOWN, 12.0, MUTED))
        .on_press(State::toggle_tasks_session_menu);
    let mut picker = col().key("task-session-picker").gap(4.0).child(trigger);
    if state.tasks_session_menu_open {
        let mut menu = col()
            .key("task-session-menu")
            .role("listbox")
            .label(name.as_str())
            .w(220.0)
            .padding(6.0)
            .gap(2.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(task_session_option(
                "task-session-all",
                all_word.as_str(),
                state.tasks_session_filter.is_none(),
                |s| s.set_tasks_session_filter(None),
            ));
        for (key, title) in sessions {
            let chosen = state.tasks_session_filter.as_deref() == Some(key.as_str());
            let key_owned = key.clone();
            menu = menu.child(task_session_option(
                &format!("task-session-{key}"),
                title.as_str(),
                chosen,
                move |s: &mut State| s.set_tasks_session_filter(Some(key_owned.clone())),
            ));
        }
        picker = picker.child(menu);
    }
    picker
}

/// One board column: its head with the count of cards in it, and its cards
/// newest first, or the word the web page says for an empty column.
fn task_board_column(state: &State, category: &str, cards: &[&TaskBoardCard]) -> El {
    let in_col = task_in_category(cards, category);
    let word = task_category_word(category);
    let count = in_col.len();
    let head_name = spaced(&word, &count.to_string());
    let ink = match category {
        "needs_you" => AMBER,
        "running" => SKY,
        "idle" => MOSS,
        _ => FAINT,
    };
    let mut column = col()
        .key(format!("task-col-{category}"))
        .grow(1.0)
        .min_w(0.0)
        .padding(10.0)
        .gap(8.0)
        .radius(12.0)
        .fill(color(RAISED))
        .child(
            row()
                .key(format!("task-col-head-{category}"))
                .w_full()
                .center_y()
                .gap(8.0)
                .label(head_name.as_str())
                .child(glyph(&icons::SPARKLES, 15.0, ink))
                .child(label(word.as_str(), 12.0, 650.0, MUTED).grow(1.0))
                .child(mono_label(count.to_string().as_str(), 12.0, 600.0, MUTED)),
        );
    if in_col.is_empty() {
        let empty = crate::i18n::shared("gui.tasks.page.empty_col").unwrap_or_default();
        column = column.child(
            label(empty.as_str(), 12.0, 450.0, MUTED).key(format!("task-col-empty-{category}")),
        );
    } else {
        for card in in_col {
            column = column.child(task_card(state, card));
        }
    }
    column
}

fn task_filter_key(filter: &str) -> String {
    match filter {
        "needs_you" => "filter-needs".to_owned(),
        other => format!("filter-{other}"),
    }
}

/// The list view's chips: All, then each offered category, with the counts of
/// the cards the board shows.
fn task_list_chips(state: &State, counts: &TaskCounts) -> El {
    let mut chips = row().key("task-filters").w_full().gap(6.0).flex_wrap();
    let at = task_filter_at(&state.tasks_filter, state.tasks_show_completed);
    for filter in task_offered_filters(state.tasks_show_completed) {
        let (word, count) = if filter == "all" {
            (
                crate::i18n::shared("gui.tasks.page.all").unwrap_or_default(),
                counts.needs_you + counts.running + counts.idle,
            )
        } else {
            (task_category_word(filter), counts.of(filter))
        };
        let name = spaced(&word, &count.to_string());
        let selected = at == filter;
        let filter_owned = filter.to_owned();
        chips = chips.child(
            row()
                .key(task_filter_key(filter).as_str())
                .role("button")
                .label(name.as_str())
                .checked(selected)
                .focusable(true)
                .h(28.0)
                .px(10.0)
                .gap(5.0)
                .center_y()
                .radius(CTL_R)
                .fill(color(if selected { SELECTED } else { PANEL }))
                .hover_fill(color(WASH))
                .child(label(
                    word.as_str(),
                    12.5,
                    600.0,
                    if selected { TEXT } else { MUTED },
                ))
                .child(mono_label(count.to_string().as_str(), 12.0, 600.0, MUTED))
                .on_press(move |s: &mut State| s.set_tasks_filter(&filter_owned)),
        );
    }
    chips
}

/// One list section: the category's name and count over its rows.
fn task_list_section(state: &State, category: &str, cards: &[&TaskBoardCard]) -> El {
    let word = task_category_word(category);
    let count = cards.len();
    let head_name = spaced(&word, &count.to_string());
    let mut rows = col().w_full().gap(6.0);
    for card in cards {
        rows = rows.child(task_card_row(state, card));
    }
    col()
        .key(format!("task-sec-{category}"))
        .w_full()
        .gap(6.0)
        .child(
            row()
                .key(format!("task-sec-head-{category}"))
                .label(head_name.as_str())
                .gap(8.0)
                .center_y()
                .child(label(word.as_str(), 12.5, 600.0, TEXT))
                .child(mono_label(count.to_string().as_str(), 12.0, 600.0, MUTED)),
        )
        .child(rows)
}

/// The Completed section at the end of the list's All view: folded to its
/// head, opening to the completed rows.
fn task_completed_fold(state: &State, cards: &[&TaskBoardCard], count: usize) -> El {
    let word = task_category_word("completed");
    let head_name = spaced(&word, &count.to_string());
    let mut section = col().key("task-completed-sec").w_full().gap(6.0).child(
        row()
            .key("tasks-completed-fold")
            .role("button")
            .label(head_name.as_str())
            .expanded(state.tasks_completed_open)
            .focusable(true)
            .h(32.0)
            .px(4.0)
            .gap(8.0)
            .center_y()
            .hover_fill(color(WASH))
            .child(glyph(&icons::CHEVRON_DOWN, 14.0, MUTED).icon_rotation(
                if state.tasks_completed_open {
                    0.0
                } else {
                    -std::f32::consts::FRAC_PI_2
                },
            ))
            .child(label(word.as_str(), 12.5, 600.0, TEXT))
            .child(mono_label(count.to_string().as_str(), 12.5, 600.0, MUTED))
            .on_press(State::toggle_tasks_completed),
    );
    if state.tasks_completed_open {
        let mut rows = col().w_full().gap(6.0);
        for card in task_in_category(cards, "completed") {
            rows = rows.child(task_card_row(state, card));
        }
        section = section.child(rows);
    }
    section
}

fn board_updating_label() -> El {
    label(
        crate::i18n::shared("gui.tasks.updating").unwrap_or_else(|| "Updating...".into()),
        12.0,
        500.0,
        MUTED,
    )
    .role("status")
    .key("board-updating")
}

fn tasks_page(state: &State, cx: &mut Cx<State>) -> El {
    let mut panel = col()
        .key("tasks-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(14.0)
        .fill(color(PAGE));
    let title = shared_word("gui.tasks.page.title", "Task Board");
    let sessions: Vec<(String, String)> = {
        let mut seen: Vec<(String, String)> = Vec::new();
        if let Some(boards) = state.boards.as_ref() {
            for card in &boards.cards {
                if !seen.iter().any(|(key, _)| *key == card.session_key) {
                    seen.push((card.session_key.clone(), card.session_title.clone()));
                }
            }
        }
        seen
    };
    let completed_count = state
        .boards
        .as_ref()
        .map(|boards| boards.completed_count)
        .unwrap_or(0);
    let picker = task_session_picker(state, &sessions);
    let right = row()
        .gap(10.0)
        .center_y()
        .child(task_completed_switch(state, completed_count))
        .child(
            row()
                .key("tasks-board-seg")
                .role("group")
                .gap(3.0)
                .padding(3.0)
                .radius(9.0)
                .fill(color(PANEL))
                .child(task_seg_button(
                    "tasks-view-board",
                    &icons::TASKS,
                    "gui.tasks.page.view_board",
                    state.task_board_view == TaskBoardView::Board,
                    TaskBoardView::Board,
                ))
                .child(task_seg_button(
                    "tasks-view-list",
                    &icons::LIST_VIEW,
                    "gui.tasks.page.view_list",
                    state.task_board_view == TaskBoardView::List,
                    TaskBoardView::List,
                )),
        );
    let close = shared_word("gui.close", "Close");
    panel = panel.child(
        row()
            .key("page-bar")
            .w_full()
            .center_y()
            .gap(12.0)
            .flex_wrap()
            .child(label(title.as_str(), FS_PAGE, 600.0, TEXT))
            .child(picker)
            .child(el().grow(1.))
            .child(right.key("tasks-toolbar"))
            .child(ghost_icon(
                "tasks-close",
                &icons::CLOSE,
                &close,
                &close,
                true,
                State::close_tasks,
            )),
    );
    if state.boards_error {
        let said = crate::i18n::shared("gui.tasks.page.error").unwrap_or_default();
        panel = panel.child(
            label(said.as_str(), 12.5, 500.0, ERROR)
                .key("tasks-error")
                .role("status"),
        );
    }
    let Some(boards) = &state.boards else {
        return panel;
    };
    let visible = task_visible_cards(
        boards,
        state.tasks_session_filter.as_deref(),
        state.tasks_show_completed,
    );
    let counts = task_counts(&visible);
    let mut body = col()
        .key("task-cards")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(8.0);
    match state.task_board_view {
        TaskBoardView::Board => {
            let width = cx
                .layout_size("task-cards")
                .map(|size| size[0])
                .filter(|w| *w > 0.)
                .unwrap_or(cx.window_size().0 - 56.);
            let columns = task_board_columns(state.tasks_show_completed);
            let across = if width <= BOARD_COMPACT {
                1
            } else if columns.len() == 4 && width <= 920. {
                2
            } else {
                columns.len()
            };
            let mut board = col().key("task-board").w_full().gap(14.);
            for categories in columns.chunks(across) {
                let mut line = row().w_full().items_start().gap(14.);
                for &category in categories {
                    line = line.child(task_board_column(state, category, &visible));
                }
                board = board.child(line);
            }
            body = body.child(board);
        }
        TaskBoardView::List => {
            body = body.child(task_list_chips(state, &counts));
            let at = task_filter_at(&state.tasks_filter, state.tasks_show_completed).to_owned();
            let sections: Vec<&str> = if at == "all" {
                vec!["needs_you", "running", "idle"]
            } else {
                vec![at.as_str()]
            };
            let mut filled = 0;
            for category in sections {
                let in_section = task_in_category(&visible, category);
                if in_section.is_empty() {
                    continue;
                }
                filled += 1;
                body = body.child(task_list_section(state, category, &in_section));
            }
            let fold = at == "all" && state.tasks_show_completed && counts.completed > 0;
            if filled == 0 && !fold {
                let empty = crate::i18n::shared("gui.tasks.page.empty_col").unwrap_or_default();
                body = body.child(label(empty.as_str(), 13.0, 500.0, MUTED).key("task-empty"));
            }
            if fold {
                body = body.child(task_completed_fold(state, &visible, counts.completed));
            }
        }
    }
    panel = panel.child(page_scroll(body, "task-cards"));
    if let Some(status) = &state.boards_status {
        panel = panel.child(label(status.as_str(), 12.5, 500.0, MUTED));
    }
    panel
}

fn dag_vertical_points(from: [f32; 2], to: [f32; 2]) -> Vec<[f32; 2]> {
    let mid = (from[1] + to[1]) / 2.0;
    let first = [from[0], mid];
    let second = [to[0], mid];
    (0..=16)
        .map(|step| {
            let t = step as f32 / 16.0;
            let one = 1.0 - t;
            [
                one * one * one * from[0]
                    + 3.0 * one * one * t * first[0]
                    + 3.0 * one * t * t * second[0]
                    + t * t * t * to[0],
                one * one * one * from[1]
                    + 3.0 * one * one * t * first[1]
                    + 3.0 * one * t * t * second[1]
                    + t * t * t * to[1],
            ]
        })
        .collect()
}

fn memory_kind_label(kind: &str) -> &'static str {
    match kind {
        "profile" => "Profile",
        "agent_case" => "Cases",
        "agent_skill" => "Skills",
        _ => "Episodes",
    }
}

/// What a kind of memory holds, said under the kind tabs.
fn memory_kind_hint(kind: &str) -> &'static str {
    match kind {
        "profile" => "What the engine gathers about you",
        "agent_case" => "Task retrospectives",
        "agent_skill" => "Ways of working distilled from cases",
        _ => "What happened in your sessions",
    }
}

/// A count as the web client's number format writes it: grouped by thousands.
fn memory_number(value: u64) -> String {
    let digits = value.to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3);
    for (index, ch) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index).is_multiple_of(3) {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

/// A counter on the memory page: the number when the store answered, or a
/// dash when its counts cannot be read as counts.
fn memory_count(ok: bool, value: u64) -> String {
    if ok {
        memory_number(value)
    } else {
        "\u{2014}".into()
    }
}

fn memory_row(state: &State, item: &MemoryItem) -> El {
    let selected = state.memory_selected.as_deref() == Some(item.id.as_str());
    let id = item.id.clone();
    let subject = if !item.subject.is_empty() {
        item.subject.as_str()
    } else if !item.summary.is_empty() {
        item.summary.as_str()
    } else {
        item.id.as_str()
    };
    let sub = if item.kind == "agent_case" {
        if !item.key_insight.is_empty() {
            item.key_insight.as_str()
        } else {
            item.body.as_str()
        }
    } else if !item.summary.is_empty() {
        item.summary.as_str()
    } else {
        item.body.as_str()
    };
    let when = item
        .timestamp
        .as_deref()
        .map(memory_when)
        .unwrap_or_default();
    let mut row = row()
        .key(format!("memory-{}", item.id))
        .role("button")
        .label(subject)
        .focusable(true)
        .center_y()
        .gap(4.0)
        .w_full()
        .radius(8.0)
        .fill(if selected {
            color(RAISED)
        } else {
            Color::TRANSPARENT
        });
    if selected {
        row = row
            .border_sides([1.0; 4], color(LINE))
            .hover_fill(color(RAISED));
    } else {
        row = row.hover_fill(color(SURFACE));
    }
    row = row
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .px(9.0)
                .py(8.0)
                .gap(1.0)
                .child(
                    label(subject, 13.0, if selected { 500.0 } else { 400.0 }, TEXT)
                        .font(TextStyle::new(13.0, if selected { 500.0 } else { 400.0 }).lh(19.5))
                        .truncate(),
                )
                .child(label(sub, 12.0, 400.0, FAINT).truncate()),
        )
        .child(
            plain_mono(when.as_str(), 11.0, 400.0, FAINT)
                .self_start()
                .mt(3.0),
        );
    row = row.on_press(move |s: &mut State| s.select_memory(&id));
    row
}

/// A memory's timestamp as the web client words it: the month and day, then
/// the clock; a stamp that does not read stays as it came.
fn memory_when(iso: &str) -> String {
    let Some(when) = crate::clock::parse(iso) else {
        return iso.to_owned();
    };
    memory_when_moment(&when)
}

fn memory_when_moment(when: &Moment) -> String {
    const MONTHS: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    let month = crate::i18n::localize(MONTHS[(when.month as usize).clamp(1, 12) - 1].to_owned());
    let day = when.day.to_string();
    let hm = format!("{:02}:{:02}", when.hour, when.minute);
    crate::i18n::fill(
        "{month} {day} {hm}",
        &[
            ("month", month.as_str()),
            ("day", day.as_str()),
            ("hm", hm.as_str()),
        ],
    )
}

/// What the picked memory is: the scores it carries as percentages and
/// bands, where it came from, and its text as prose.
fn memory_detail(item: &MemoryItem) -> El {
    let mut detail = col().key("memory-detail").w_full().min_w(0.0).gap(0.0);
    if item.kind == "profile"
        && let Some(data) = &item.profile_data
        && !data.is_empty()
    {
        return detail.child(memory_profile_card(data));
    }
    let name = if item.subject.trim().is_empty() {
        memory_kind_label(&item.kind)
    } else {
        item.subject.as_str()
    };
    let mut meta_parts = vec![memory_kind_label(&item.kind).to_owned()];
    if let Some(when) = item.timestamp.as_deref().filter(|value| !value.is_empty()) {
        meta_parts.push(memory_when(when));
    }
    let mut meta = row()
        .w_full()
        .min_w(0.0)
        .items_center()
        .flex_wrap()
        .gaps(4.0, 9.0)
        .mt(5.0)
        .child(plain(
            meta_parts.join(" \u{b7} ").as_str(),
            13.0,
            400.0,
            MUTED,
        ));
    if let Some(session) = item.session_id.as_deref().filter(|value| !value.is_empty()) {
        let caption = crate::i18n::localize("Session".into());
        meta = meta.child(plain_mono(
            dotted(&caption, &session).as_str(),
            10.5,
            400.0,
            FAINT,
        ));
    }
    detail = detail.child(
        row().w_full().items_start().gap(10.0).child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(0.0)
                .child(
                    plain(name, 16.0, 600.0, TEXT)
                        .font(TextStyle::new(16.0, 600.0).lh(21.6))
                        .wrap_anywhere(),
                )
                .child(meta),
        ),
    );
    let scores: Vec<(&str, f64)> = [
        ("Confidence", item.confidence),
        ("Maturity", item.maturity_score),
        ("Quality", item.quality_score),
    ]
    .into_iter()
    .filter_map(|(caption, value)| value.map(|value| (caption, value)))
    .collect();
    let scores_empty = scores.is_empty();
    if !scores.is_empty() {
        let tracks: Vec<rune::GridTrack> = (0..scores.len())
            .map(|_| rune::GridTrack::new(0.0, 1.0))
            .collect();
        let mut strip = el()
            .key("memory-scores")
            .w_full()
            .grid_columns(&tracks)
            .gaps(0.0, 22.0)
            .mt(16.0)
            .mb(2.0)
            .pt(13.0)
            .px(16.0)
            .pb(14.0)
            .radius(12.0)
            .border_layout()
            .fill(color(SURFACE))
            .border_sides([1.0; 4], color(LINE_SOFT));
        for (index, (caption, value)) in scores.into_iter().enumerate() {
            strip = strip.child(memory_score(caption, value, index == 0));
        }
        detail = detail.child(strip);
    }
    let mut sections: Vec<(&str, &str)> = Vec::new();
    if item.kind == "agent_case" {
        if !item.body.is_empty() {
            sections.push(("Approach", item.body.as_str()));
        }
        if !item.key_insight.is_empty() {
            sections.push(("Key insight", item.key_insight.as_str()));
        }
    } else {
        let text = if !item.body.is_empty() {
            item.body.as_str()
        } else {
            item.summary.as_str()
        };
        sections.push(("Detail", text));
    }
    if !sections.is_empty() {
        let kit = raven_kit(light_mode());
        let style = prose(&kit)
            .body_font(TextStyle::new(14.0, 400.0).lh(25.2))
            .list_item_line_height(25.2);
        let strip_margin = if scores_empty { 12.0 } else { 10.0 };
        for (index, (caption, body_text)) in sections.into_iter().enumerate() {
            let cap = crate::i18n::localize(caption.to_owned()).to_uppercase();
            detail = detail.child(
                col()
                    .w_full()
                    .min_w(0.0)
                    .mt(if index == 0 { strip_margin } else { 12.0 })
                    .pt(14.0)
                    .pb(14.0)
                    .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
                    .child(
                        text(cap)
                            .font(TextStyle::new(11.0, 400.0).mono().lh(16.5).tracking(1.32))
                            .color(color(FAINT))
                            .mb(9.0),
                    )
                    .child(
                        Markdown::new(body_text)
                            .selectable(true)
                            .wrap_code(true)
                            .render(&style),
                    ),
            );
        }
    }
    detail
}

/// One score a memory carries: its name, the share as a percentage, and the
/// word the share bands it in.
fn memory_score(caption: &str, value: f64, first: bool) -> El {
    let share = score_share(value);
    let pct = format!("{}%", (share * 100.0).round() as i64);
    let (band, ink) = score_band(share);
    let mut cell = col().grow(1.0).min_w(0.0).gap(0.0);
    if !first {
        cell = cell
            .pl(22.0)
            .border_sides([0.0, 0.0, 0.0, 1.0], color(LINE_SOFT));
    }
    cell.child(
        text(crate::i18n::localize(caption.to_owned()).to_uppercase())
            .font(TextStyle::new(10.5, 400.0).mono().lh(15.75).tracking(1.26))
            .color(color(FAINT)),
    )
    .child(
        text(pct)
            .font(TextStyle::new(25.0, 600.0).mono().lh(31.25).tracking(-0.5))
            .color(color(TEXT))
            .mt(3.0),
    )
    .child(
        row()
            .gap(5.0)
            .center_y()
            .mt(3.0)
            .child(el().size(6.0, 6.0).radius(3.0).fill(color(ink)))
            .child(
                text(crate::i18n::localize(band.to_owned()))
                    .font(TextStyle::new(12.0, 400.0).lh(18.0))
                    .color(color(ink)),
            ),
    )
}

/// The share a score names: a 0..1 fraction, or a 0..100 percentage.
fn score_share(value: f64) -> f64 {
    if value > 1.0 { value / 100.0 } else { value }
}

/// The word a share is banded in, and the ink it wears.
fn score_band(share: f64) -> (&'static str, Tone) {
    if share >= 0.8 {
        ("High", MOSS)
    } else if share >= 0.5 {
        ("Medium", GOLD)
    } else {
        ("Low", CLAY)
    }
}

/// A profile's engine-shaped values, stacked key over value in a card: a
/// millisecond stamp reads as a date and the rest as text.
fn memory_profile_card(data: &Map<String, Value>) -> El {
    let mut card = col()
        .key("memory-profile")
        .w_full()
        .padding(4.0)
        .px(16.0)
        .radius(12.0)
        .border_layout()
        .fill(color(INK))
        .border_sides([1.0; 4], color(LINE))
        .box_shadows_slice(&elevation(light_mode()));
    let rows: Vec<(&String, &Value, String)> = data
        .iter()
        .filter_map(|(key, value)| {
            let text = if key.to_ascii_lowercase().ends_with("_ms")
                && let Some(ms) = value.as_f64()
                && ms > 1e12
            {
                crate::clock::from_epoch(ms / 1000.0)
                    .map(|moment| memory_when_moment(&moment))
                    .unwrap_or_default()
            } else {
                memory_profile_value(value)
            };
            (!text.is_empty()).then_some((key, value, text))
        })
        .collect();
    let total = rows.len();
    for (index, (key, _value, value_text)) in rows.into_iter().enumerate() {
        let mut row_el = col().w_full().min_w(0.0).gap(0.0).py(12.0);
        if index + 1 < total {
            row_el = row_el.border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT));
        }
        card = card.child(
            row_el
                .child(
                    text(key.to_uppercase())
                        .font(TextStyle::new(10.5, 400.0).mono().lh(15.75).tracking(1.05))
                        .color(color(FAINT))
                        .mb(4.0),
                )
                .child(
                    text(value_text)
                        .font(TextStyle::new(13.0, 400.0).lh(22.75))
                        .color(color(TEXT))
                        .wrap_anywhere(),
                ),
        );
    }
    card
}

fn memory_profile_value(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        Value::Bool(flag) => flag.to_string(),
        Value::Number(number) => number.to_string(),
        Value::Array(items) => items
            .iter()
            .map(memory_profile_value)
            .filter(|text| !text.is_empty())
            .collect::<Vec<_>>()
            .join("\n"),
        Value::Object(map) => map
            .iter()
            .map(|(key, item)| format!("{key}: {}", memory_profile_value(item)))
            .collect::<Vec<_>>()
            .join(" \u{b7} "),
    }
}

fn memory_source_switch(state: &State, width: f32) -> Option<El> {
    let stats = state.memory_stats.as_ref()?;
    if stats.backend.is_none() && stats.available_backends.is_empty() {
        return None;
    }
    let mut group = el()
        .key("memory-backends")
        .role("group")
        .label(crate::i18n::localize("Memory source".into()))
        .w(width)
        .max_w(width)
        .grid_columns(&[
            rune::GridTrack::new(0.0, 1.0),
            rune::GridTrack::new(0.0, 1.0),
            rune::GridTrack::new(0.0, 0.75),
        ])
        .gap(2.0)
        .padding(2.0)
        .radius(9.0)
        .border_layout()
        .fill(color(SURFACE));
    for (name, title) in [
        ("everos", "Local EverOS"),
        ("everos-cloud", "EverOS Cloud"),
        ("everme", "EverMe"),
    ] {
        let available = stats.available_backends.iter().any(|other| other == name);
        let selected = stats.backend.as_deref() == Some(name);
        let enabled = available && !state.memory_switch_busy;
        let mut control = row()
            .key(format!("memory-backend-{name}"))
            .role("button")
            .label(crate::i18n::localize(title.into()))
            .checked(selected)
            .focusable(enabled)
            .disabled(!enabled)
            .min_w(0.0)
            .py(5.0)
            .px(4.0)
            .radius(7.0)
            .center()
            .fill(if selected {
                color(PAPER)
            } else {
                Color::TRANSPARENT
            })
            .child(
                plain(
                    crate::i18n::localize(title.into()),
                    11.5,
                    400.0,
                    if selected { TEXT } else { MUTED },
                )
                .truncate(),
            );
        if selected {
            control = control.box_shadow(rune::Shadow {
                inset: true,
                ..shadow(0.0, 0.0, 1.0, color(LINE_SOFT))
            });
        } else if enabled {
            control = control.hover_fill(color(RAISED));
        }
        if enabled {
            control = control.on_press(move |s: &mut State| {
                s.switch_memory_backend(name);
            });
        } else {
            control = control.opacity(0.45);
        }
        if !available {
            let help = if name == "everme" {
                "Run evercli plugin install raven in a terminal, then restart Raven."
            } else {
                "Not installed in this Raven"
            };
            control = control.help(crate::i18n::localize(help.into()));
        }
        group = group.child(control);
    }
    Some(group)
}

/// Which pane the memory page shows below its counters.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum MemoryPane {
    Store,
    LocalStart,
    CloudKey,
    EverMeSetup,
    Note,
    Switching,
    Error,
}

fn memory_pane(
    stats: Option<&MemoryStats>,
    cloud_rejected: bool,
    cloud_editing: bool,
    switching: bool,
    has_error: bool,
) -> MemoryPane {
    if switching {
        return MemoryPane::Switching;
    }
    if let Some(stats) = stats {
        if stats.backend.as_deref() == Some("everme")
            && stats.everme_status.as_deref() != Some("ready")
        {
            return MemoryPane::EverMeSetup;
        }
        if stats.backend.as_deref() == Some("everos-cloud")
            && stats
                .available_backends
                .iter()
                .any(|name| name == "everos-cloud")
            && (!stats.cloud_key_set || cloud_rejected || cloud_editing)
        {
            return MemoryPane::CloudKey;
        }
        if stats.backend.as_deref() == Some("everos")
            && stats.available_backends.iter().any(|name| name == "everos")
            && !stats.local_running
        {
            return MemoryPane::LocalStart;
        }
        if stats.note.is_some() {
            return MemoryPane::Note;
        }
    }
    if has_error {
        return MemoryPane::Error;
    }
    MemoryPane::Store
}

/// The backend's catalogue word, when this install knows it.
fn memory_backend_label(backend: Option<&str>) -> Option<&'static str> {
    match backend {
        Some("everos") => Some("Local EverOS"),
        Some("everos-cloud") => Some("EverOS Cloud"),
        Some("everme") => Some("EverMe"),
        _ => None,
    }
}

const HERO_TEXT: Tone = Tone::fixed(0xfffdf5);
const HERO_KPI: Tone = Tone::rgba(0xfffdf5, 0.88, 0xfffdf5, 0.88);
const HERO_ACCENT: Tone = Tone::fixed(0xffe9a6);
const HERO_FROM: Tone = Tone::fixed(0x7e6328);
const HERO_TO: Tone = Tone::fixed(0xa3884a);
const HERO_SUB: Tone = Tone::rgba(0xfffdf5, 0.92, 0xfffdf5, 0.92);
const HERO_RULE: Tone = Tone::rgba(0xfffdf5, 0.24, 0xfffdf5, 0.24);

const MEMORY_PAGE_SIDE: f32 = 26.0;
const MEMORY_CONTAINER_COMPACT: f32 = 919.0;
const MEMORY_KPI_WRAP: f32 = 539.0;
const MEMORY_STACK_WIDTH: f32 = 900.0;
const MEMORY_PHONE_WIDTH: f32 = PHONE;
const MEMORY_SHORT_HEIGHT: f32 = 800.0;
const MEMORY_TWO_PANE_MIN: f32 = 280.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct MemoryPageLayout {
    compact: bool,
    phone: bool,
    stacked: bool,
    kpi_two_cols: bool,
    short: bool,
}

fn memory_page_layout(width: f32, height: f32) -> MemoryPageLayout {
    let container = (width - MEMORY_PAGE_SIDE * 2.0).max(0.0);
    MemoryPageLayout {
        compact: container <= MEMORY_CONTAINER_COMPACT,
        phone: width < MEMORY_PHONE_WIDTH,
        stacked: width >= MEMORY_PHONE_WIDTH && width <= MEMORY_STACK_WIDTH,
        kpi_two_cols: container <= MEMORY_KPI_WRAP,
        short: height <= MEMORY_SHORT_HEIGHT,
    }
}

impl MemoryPageLayout {
    fn page_padding(self) -> [f32; 4] {
        [24.0, 26.0, 22.0, 26.0]
    }

    fn gap(self) -> f32 {
        16.0
    }

    fn hero_padding(self) -> [f32; 4] {
        if self.short {
            [13.0, 26.0, 11.0, 26.0]
        } else {
            [24.0, 30.0, 20.0, 30.0]
        }
    }

    fn hero_height(self) -> f32 {
        if self.short { 132.0 } else { 228.0 }
    }

    fn hero_title_size(self) -> f32 {
        if self.short { 22.0 } else { 30.0 }
    }

    fn hero_shows_sub(self) -> bool {
        !self.short
    }

    fn figure_size(self, _content_width: f32) -> (f32, f32) {
        if self.compact || self.phone {
            (0.0, 0.0)
        } else {
            (420.0, self.hero_height())
        }
    }

    fn main_padding(self) -> [f32; 4] {
        if self.stacked || self.phone {
            [14.0, 16.0, 18.0, 16.0]
        } else {
            [22.0, 28.0, 22.0, 28.0]
        }
    }

    fn solo_padding(self) -> [f32; 4] {
        if self.stacked || self.phone {
            [14.0, 16.0, 18.0, 16.0]
        } else {
            [22.0, 32.0, 22.0, 32.0]
        }
    }
}

/// Where a linear gradient at 100deg holds its first colour: `max(42%, 600px)`
/// along the box's gradient line.
fn memory_hero_stops(width: f32, height: f32) -> Vec<(f32, Color)> {
    let angle = 100f32.to_radians();
    let line = (width * angle.sin()).abs() + (height * angle.cos()).abs();
    let stop = if line <= 0.0 {
        1.0
    } else {
        (600.0_f32.max(line * 0.42) / line).min(1.0)
    };
    if stop >= 1.0 {
        vec![(0.0, color(HERO_FROM)), (1.0, color(HERO_FROM))]
    } else {
        vec![
            (0.0, color(HERO_FROM)),
            (stop, color(HERO_FROM)),
            (1.0, color(HERO_TO)),
        ]
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct MemoryHeroState {
    counts: bool,
    switchable: bool,
    source: Option<&'static str>,
    shape: &'static str,
}

fn hero_shape(kind: &str, pane: MemoryPane) -> &'static str {
    if pane == MemoryPane::Store {
        crate::memory_figure::kind_shape(kind)
    } else {
        "nebula"
    }
}

fn memory_hero_state(stats: Option<&MemoryStats>, kind: &str, pane: MemoryPane) -> MemoryHeroState {
    let switchable = pane == MemoryPane::Store;
    MemoryHeroState {
        counts: switchable && stats.is_some_and(|stats| stats.ok),
        switchable,
        source: memory_backend_label(stats.and_then(|stats| stats.backend.as_deref())),
        shape: hero_shape(kind, pane),
    }
}

pub(crate) fn memory_figure_shape(state: &State) -> &'static str {
    let pane = memory_pane(
        state.memory_stats.as_ref(),
        state.memory_cloud_rejected,
        state.memory_cloud_editing,
        state.memory_switching,
        state.memory_error.is_some(),
    );
    hero_shape(&state.memory_kind, pane)
}

pub(crate) fn memory_figure_visible(state: &State) -> bool {
    state.memory_open
        && state.preview_page.is_none()
        && state.lightbox.is_none()
        && !state.export_open
        && !state.onboard_open
        && !state.browser_open
        && !state.trajectory_open
        && !state.extagents_open
        && !state.subagents_open
        && !state.knowledge_open
}

fn memory_figure(state: &State, shape: &str, width: f32, height: f32) -> El {
    use crate::memory_figure::{FIGURE_HEIGHT, FIGURE_WIDTH};
    let mut figure = col()
        .key("memory-figure")
        .w(width)
        .h(height)
        .min_w(0.0)
        .clip_soft(0.0)
        .role("presentation")
        .a11y_hidden()
        .on_pointer_move_local(|s: &mut State, p: rune::PointerEvent, tx: &mut rune::Tx| {
            if p.w > 0.0 {
                s.memory_figure.set_pointer((p.x / p.w) * 2.0 - 1.0);
            }
            tx.live_only();
        })
        .on_hover_change(|s: &mut State, inside: bool, tx: &mut rune::Tx| {
            if !inside {
                s.memory_figure.set_pointer(0.0);
            }
            tx.live_only();
        });
    let fallback;
    let letters: &[crate::memory_figure::FigureLetter] =
        if state.memory_figure.shape() == shape && !state.memory_figure.letters().is_empty() {
            state.memory_figure.letters()
        } else {
            fallback = crate::memory_figure::letters(shape, FIGURE_WIDTH, FIGURE_HEIGHT);
            &fallback
        };
    let scale = width.min(height) / FIGURE_WIDTH.min(FIGURE_HEIGHT);
    let dx = (width - FIGURE_WIDTH * scale) * 0.5;
    let dy = (height - FIGURE_HEIGHT * scale) * 0.5;
    for letter in letters {
        let tone = match letter.tone {
            1 => HERO_ACCENT,
            2 => Tone::fixed(0xa8e6cf),
            3 => Tone::fixed(0xf4c4ce),
            _ => Tone::fixed(0xfcf8eb),
        };
        figure = figure.child(
            text(letter.glyph.to_string())
                .font(
                    TextStyle::new(letter.size, 500.0)
                        .mono()
                        .lh(letter.size + 2.0),
                )
                .color(color(tone))
                .opacity(letter.alpha.clamp(0.05, 1.0))
                .absolute(
                    dx + letter.x * scale - letter.size * 0.32,
                    dy + letter.y * scale - letter.size * 0.5,
                ),
        );
    }
    figure
}

fn memory_title(size: f32, wrap: bool) -> El {
    let raw = crate::i18n::localize("What Raven {accent}".into());
    let (content, accent_span) = match raw.split_once("{accent}") {
        Some((before, after)) => {
            let accent = crate::i18n::localize("remembers".into());
            let content = format!("{before}{accent}{after}");
            let span = if accent.is_empty() {
                None
            } else {
                Some(
                    rune::Span::new(before.len(), before.len() + accent.len())
                        .size(size * 1.16)
                        .italic()
                        .color(color(HERO_TEXT)),
                )
            };
            (content, span)
        }
        None => (raw, None),
    };
    let title = if let Some(span) = accent_span {
        rune::rich(content, vec![span])
    } else {
        text(content)
    };
    let title = title
        .key("memory-hero-title")
        .font(
            TextStyle::new(size, 500.0)
                .lh(size * 1.1)
                .tracking(-size * 0.035),
        )
        .color(color(HERO_TEXT));
    if wrap { title.wrap() } else { title }
}

fn memory_hero(state: &State, pane: MemoryPane, page: MemoryPageLayout, content_width: f32) -> El {
    let stats = state.memory_stats.as_ref();
    let hero = memory_hero_state(stats, &state.memory_kind, pane);
    let everme = stats.is_some_and(|stats| stats.backend.as_deref() == Some("everme"));
    let pad = page.hero_padding();
    let hero_auto = page.kpi_two_cols;
    let mut text_col = if page.phone && hero_auto {
        col().w_full().min_w(0.0)
    } else if page.phone {
        col().w_full().h_full().min_w(0.0)
    } else {
        col().grow(1.0).min_w(0.0).h_full()
    }
    .pt(pad[0])
    .pr(pad[1])
    .pb(pad[2])
    .pl(pad[3])
    .gap(0.0);
    if everme {
        let connected = !state.memory_switching
            && stats.is_some_and(|stats| stats.everme_status.as_deref() == Some("ready"));
        let said = if connected {
            "Connected to EverMe"
        } else {
            "EverMe"
        };
        text_col = text_col.child(
            row().key("memory-hero-eyebrow").role("status").child(
                label(said, 12.5, 500.0, HERO_ACCENT)
                    .font(TextStyle::new(12.5, 500.0).lh(18.75).tracking(0.25)),
            ),
        );
    } else if let Some(source) = hero.source {
        let source = crate::i18n::localize(source.to_owned());
        let said = crate::i18n::fill("[ Kept by {source} ]", &[("source", &source)]);
        text_col = text_col.child(
            row().key("memory-hero-eyebrow").child(
                label(said.as_str(), 12.5, 500.0, HERO_ACCENT)
                    .font(TextStyle::new(12.5, 500.0).lh(18.75).tracking(0.25)),
            ),
        );
    }
    text_col = text_col
        .child(memory_title(page.hero_title_size(), true).mt(if page.short { 3.0 } else { 8.0 }));
    if page.hero_shows_sub() {
        let sub = if everme {
            "Search your memories, read your profile, or look up episodes and cases by session."
        } else {
            "Every session leaves a trace: episodes, a profile of you, and the cases and skills learned from them."
        };
        text_col = text_col.child(
            label(sub, 13.5, 400.0, HERO_SUB)
                .font(TextStyle::new(13.5, 400.0).lh(20.25))
                .mt(8.0)
                .max_w(520.0)
                .wrap_anywhere(),
        );
    }
    if !hero_auto {
        text_col = text_col.child(rune::spacer());
    }
    let mut kpi_items = Vec::with_capacity(4);
    for (index, kind) in ["episode", "profile", "agent_case", "agent_skill"]
        .into_iter()
        .enumerate()
    {
        let word = crate::i18n::localize(memory_kind_label(kind).to_owned());
        let pressed = hero.switchable && state.memory_kind == kind;
        let first = index == 0 || (page.kpi_two_cols && index == 2);
        let mut kpi = col()
            .key(format!("memory-kind-{kind}"))
            .role("button")
            .label(word.clone())
            .checked(pressed)
            .focusable(hero.switchable)
            .disabled(!hero.switchable)
            .min_w(0.0)
            .pt(2.0)
            .pb(6.0)
            .pr(18.0)
            .pl(if first { 0.0 } else { 18.0 })
            .gap(1.0);
        if !first {
            kpi = kpi.border_sides([0.0, 0.0, 0.0, 1.0], color(HERO_RULE));
        }
        if hero.switchable {
            kpi = kpi.hover_group_pointer();
        }
        if !everme {
            let count = stats.map(|stats| match kind {
                "profile" => stats.profiles,
                "agent_case" => stats.agent_cases,
                "agent_skill" => stats.agent_skills,
                _ => stats.episodes,
            });
            let value = if hero.counts {
                memory_count(true, count.unwrap_or(0))
            } else {
                "\u{2014}".to_owned()
            };
            let value_size = if page.short { 20.0 } else { 24.0 };
            kpi = kpi.child(
                label(value.as_str(), value_size, 500.0, HERO_TEXT)
                    .font(
                        TextStyle::new(value_size, 500.0)
                            .lh(value_size * 1.15)
                            .tracking(-value_size * 0.02),
                    )
                    .max_lines(1)
                    .group_color(color(HERO_TEXT)),
            );
        }
        kpi = kpi.child(
            text(word)
                .font(TextStyle::new(12.5, 400.0).lh(18.75))
                .color(color(if pressed { HERO_TEXT } else { HERO_KPI }))
                .group_color(color(HERO_TEXT)),
        );
        if pressed {
            let left = if first { 0.0 } else { 18.0 };
            kpi = kpi.child(
                el().key(format!("memory-kind-mark-{kind}"))
                    .w(24.0)
                    .h(2.0)
                    .radius(2.0)
                    .fill(color(HERO_ACCENT))
                    .pin(Some(left), None, None, Some(-3.0)),
            );
        }
        if hero.switchable {
            kpi = kpi.on_press(move |s: &mut State| s.set_memory_kind(kind));
        }
        kpi_items.push(kpi);
    }
    let kpi_cols = if page.kpi_two_cols { 2 } else { 4 };
    let kpi_tracks: Vec<rune::GridTrack> = (0..kpi_cols)
        .map(|_| rune::GridTrack::new(0.0, 1.0))
        .collect();
    let mut kpis = el().key("memory-kpis").w_full().grid_columns(&kpi_tracks);
    if page.kpi_two_cols {
        kpis = kpis.gaps(10.0, 0.0).mt(14.0);
    } else {
        kpis = kpis.max_w(540.0);
    }
    for item in kpi_items {
        kpis = kpis.child(item);
    }
    text_col = text_col.child(kpis);
    let (figure_width, figure_height) = page.figure_size(content_width);
    if hero_auto {
        let stops = memory_hero_stops(content_width, 0.0);
        col()
            .key("memory-hero")
            .w_full()
            .radius(18.0)
            .clip_rounded(18.0)
            .linear_gradient(100f32.to_radians(), stops)
            .child(text_col)
    } else if page.phone {
        let hero_height = page.hero_height();
        let stops = memory_hero_stops(content_width, hero_height);
        col()
            .key("memory-hero")
            .w_full()
            .h(hero_height)
            .radius(18.0)
            .clip_rounded(18.0)
            .linear_gradient(100f32.to_radians(), stops)
            .child(text_col)
    } else {
        let hero_height = page.hero_height();
        let stops = memory_hero_stops(content_width, hero_height);
        let mut hero_row = row()
            .key("memory-hero")
            .w_full()
            .h(hero_height)
            .radius(18.0)
            .clip_rounded(18.0)
            .linear_gradient(100f32.to_radians(), stops)
            .child(text_col);
        if figure_width >= 16.0 && figure_height >= 16.0 {
            hero_row = hero_row.child(memory_figure(
                state,
                hero.shape,
                figure_width,
                figure_height,
            ));
        }
        hero_row
    }
}

/// A pane the memory page shows in place of the store: the centered mark,
/// title, sentence and one control of `.two-pane-none`.
static MEM_GLYPH_ICON: Icon = Icon {
    name: "mem-glyph",
    view: 24.0,
    body: r#"<path d="m12 4.5 8 4-8 4-8-4z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/><path d="m4 12.5 8 4 8-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/><path d="m4 16.5 8 4 8-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static MEM_CLOUD_ICON: Icon = Icon {
    name: "mem-cloud",
    view: 24.0,
    body: r#"<path d="M7.5 18.5h9a4 4 0 0 0 .6-7.95A6 6 0 0 0 5.6 9.4a4.55 4.55 0 0 0 1.9 9.1Z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/>"#,
};
static MEM_LOCAL_ICON: Icon = Icon {
    name: "mem-local",
    view: 24.0,
    body: r#"<path d="M4.5 6.5h15v11h-15zM4.5 10.5h15M7 14h3" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/>"#,
};
static MEM_PICK_ICON: Icon = Icon {
    name: "mem-pick",
    view: 24.0,
    body: r#"<rect x="3.5" y="4.5" width="17" height="15" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M9.5 4.5v15M6 8.5h1M6 11.5h1" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>"#,
};

#[derive(Clone, Copy, PartialEq, Eq)]
enum MemoryButtonKind {
    Normal,
    Go,
    Ghost,
}

fn memory_mini(
    state: &State,
    key: &str,
    title: &str,
    kind: MemoryButtonKind,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let (bg, border, ink) = match kind {
        MemoryButtonKind::Normal => (color(INK), color(LINE), TEXT),
        MemoryButtonKind::Go => (color(TEXT), color(TEXT), INK),
        MemoryButtonKind::Ghost => (Color::TRANSPARENT, color(LINE), MUTED),
    };
    let mut label_el = text(title.clone())
        .font(TextStyle::new(12.5, 400.0).lh(18.75))
        .color(color(ink));
    if kind == MemoryButtonKind::Ghost {
        label_el = label_el.group_color(color(TEXT));
    }
    let mut control = row()
        .key(key)
        .role("button")
        .label(title.clone())
        .focusable(enabled)
        .disabled(!enabled)
        .h(28.0)
        .px(12.0)
        .gap(6.0)
        .center()
        .radius(7.0)
        .min_w(if state.language == "en" { 96.0 } else { 68.0 })
        .border_layout()
        .fill(bg)
        .border_sides([1.0; 4], border)
        .child(label_el);
    control = match kind {
        MemoryButtonKind::Normal => control
            .hover_fill(color(SURFACE))
            .hover_border(color(MUTED)),
        MemoryButtonKind::Go => control.hover_brightness(1.18),
        MemoryButtonKind::Ghost => control.hover_group_pointer().hover_border(color(FAINT)),
    };
    if !enabled {
        control = control.opacity(0.4);
    } else {
        control = control.on_press(action);
    }
    control
}

fn memory_none(
    key: &str,
    title: Option<&str>,
    body: Option<&str>,
    detail: Option<&str>,
    action: Option<El>,
) -> El {
    let titled = title.is_some();
    let mut none = col()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .items_center()
        .justify_center()
        .pt(32.0)
        .px(24.0)
        .pb(56.0);
    if !key.is_empty() {
        none = none.key(key);
    }
    let mut mark = col()
        .size(44.0, 44.0)
        .center()
        .radius(12.0)
        .mb(if titled { 14.0 } else { 8.0 })
        .child(glyph(
            if titled {
                &MEM_GLYPH_ICON
            } else {
                &MEM_PICK_ICON
            },
            20.0,
            FAINT,
        ));
    if titled {
        mark = mark.fill(color(SURFACE)).box_shadow(rune::Shadow {
            inset: true,
            ..shadow(0.0, 0.0, 1.0, color(LINE_SOFT))
        });
    }
    none = none.child(mark);
    if let Some(title) = title {
        none = none.child(
            text(crate::i18n::localize(title.to_owned()))
                .font(TextStyle::new(14.0, 600.0).lh(21.0))
                .color(color(TEXT))
                .align(rune::Align::Center),
        );
    }
    if let Some(body) = body {
        none = none.child(
            text(crate::i18n::localize(body.to_owned()))
                .font(TextStyle::new(12.5, 400.0).lh(20.0))
                .color(color(if titled { MUTED } else { FAINT }))
                .align(rune::Align::Center)
                .wrap_anywhere()
                .max_w(325.0)
                .mt(if titled { 5.0 } else { 0.0 }),
        );
    }
    if let Some(detail) = detail {
        none = none.child(
            text(crate::i18n::localize(detail.to_owned()))
                .font(TextStyle::new(11.0, 400.0).mono().lh(16.5))
                .color(color(FAINT))
                .align(rune::Align::Center)
                .wrap_anywhere()
                .max_w(352.0)
                .mt(8.0),
        );
    }
    if let Some(action) = action {
        none = none.child(action.mt(16.0));
    }
    none
}

/// The solo two-pane frame the memory page shows in place of the store:
/// a bordered paper card with the main column's padding.
fn memory_solo_frame(page: MemoryPageLayout, content: El) -> El {
    let pad = page.solo_padding();
    col()
        .key("memory-pane")
        .w_full()
        .grow(1.0)
        .min_h(MEMORY_TWO_PANE_MIN)
        .radius(14.0)
        .clip_rounded(14.0)
        .border_layout()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(LINE))
        .child(
            col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .min_h(0.0)
                .pt(pad[0])
                .pr(pad[1])
                .pb(pad[2])
                .pl(pad[3])
                .child(content),
        )
}

fn memory_connect(
    key: &str,
    icon: Option<&'static Icon>,
    spinner_on: bool,
    title: &str,
    sub: Option<&str>,
    row: Option<El>,
    notes: Vec<El>,
) -> El {
    let mut inner = col().key(key).w_full().max_w(400.0).items_center();
    let mut mark = col()
        .size(44.0, 44.0)
        .center()
        .radius(12.0)
        .fill(color(RAISED))
        .mb(14.0);
    if spinner_on {
        mark = mark.child(spinner(14.0, FAINT));
    } else if let Some(icon) = icon {
        mark = mark.child(glyph(icon, 21.0, FAINT));
    }
    inner = inner.child(mark);
    inner = inner.child(
        text(crate::i18n::localize(title.to_owned()))
            .font(TextStyle::new(16.0, 600.0).lh(24.0))
            .color(color(TEXT))
            .align(rune::Align::Center),
    );
    if let Some(sub) = sub {
        inner = inner.child(
            text(crate::i18n::localize(sub.to_owned()))
                .font(TextStyle::new(13.0, 400.0).lh(22.1))
                .color(color(MUTED))
                .align(rune::Align::Center)
                .wrap_anywhere()
                .w_full()
                .mt(7.0),
        );
    }
    if let Some(row) = row {
        inner = inner.child(row.mt(18.0));
    }
    for note in notes {
        inner = inner.child(note);
    }
    col()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .items_center()
        .justify_center()
        .pt(32.0)
        .px(24.0)
        .pb(56.0)
        .child(inner)
}

fn memory_note_line(key: &str, message: &str) -> El {
    row().key(key).role("alert").w_full().mt(8.0).child(
        text(crate::i18n::localize(message.to_owned()))
            .font(TextStyle::new(11.5, 400.0).lh(19.55))
            .color(color(CLAY))
            .align(rune::Align::Center)
            .wrap_anywhere()
            .w_full(),
    )
}

/// The local backend with no server: the one action that brings it back.
fn memory_local_panel(state: &State, page: MemoryPageLayout) -> El {
    let theirs = state
        .memory_stats
        .as_ref()
        .is_some_and(|stats| !stats.local_startable);
    let sub = if theirs {
        "This EverOS is one you manage, so Raven does not start it. Start it yourself; Raven reads it as soon as it answers."
    } else {
        "Start it here; Raven uses it to keep long-term memory on this machine."
    };
    let action = if theirs {
        memory_mini(
            state,
            "memory-local-recheck",
            "Check again",
            MemoryButtonKind::Normal,
            true,
            State::recheck_memory,
        )
    } else {
        memory_mini(
            state,
            "memory-local-start",
            if state.memory_local_busy {
                "Starting..."
            } else {
                "Start EverOS"
            },
            MemoryButtonKind::Normal,
            !state.memory_local_busy,
            State::start_memory_local,
        )
    };
    let note = state
        .memory_local_error
        .as_deref()
        .map(|error| memory_note_line("memory-local-error", error));
    let row_el = row()
        .w_full()
        .center_y()
        .justify_center()
        .gap(8.0)
        .child(action);
    memory_solo_frame(
        page,
        memory_connect(
            "memory-local-panel",
            Some(&MEM_LOCAL_ICON),
            false,
            "Local EverOS is not running",
            Some(sub),
            Some(row_el),
            note.into_iter().collect(),
        ),
    )
}

/// The hosted backend with no key on file, or with a key being replaced: one
/// field and one save, the way the web client's panel does it.
fn memory_cloud_panel(state: &State, page: MemoryPageLayout) -> El {
    let editing = state
        .memory_stats
        .as_ref()
        .is_some_and(|stats| stats.cloud_key_set);
    let title = if editing {
        "Update EverOS Cloud key"
    } else {
        "Connect EverOS Cloud"
    };
    let sub = if editing {
        "Paste a new key to replace the one on file."
    } else {
        "Long-term memory runs on the hosted EverOS. Paste an API key to turn it on."
    };
    let placeholder = crate::i18n::localize("EverOS Cloud API key".into());
    let mut input = text_input(
        &state.memory_cloud_key,
        TextStyle::new(13.0, 400.0).lh(19.5),
    )
    .key("memory-cloud-key")
    .label(placeholder.clone())
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(11.0)
    .radius(8.0)
    .border_layout()
    .color(color(TEXT))
    .fill(color(PAPER))
    .border_sides([1.0; 4], color(LINE))
    .focus_within_ring(1.0, -1.0, color(FOCUS_WARM))
    .placeholder(placeholder, color(PH))
    .secure()
    .on_edit(|s: &mut State| &mut s.memory_cloud_key)
    .on_submit(|s: &mut State, _| s.save_memory_cloud_key());
    if state.memory_cloud_busy {
        input = input.disabled(true);
    }
    let ready = !state.memory_cloud_busy && !state.memory_cloud_key.text.trim().is_empty();
    let save = memory_mini(
        state,
        "memory-cloud-save",
        if state.memory_cloud_busy {
            "Checking..."
        } else {
            "Save"
        },
        MemoryButtonKind::Normal,
        ready,
        State::save_memory_cloud_key,
    );
    let row_el = row().w_full().gap(8.0).center_y().child(input).child(save);
    let note = state
        .memory_cloud_error
        .as_deref()
        .map(|error| memory_note_line("memory-cloud-error", error));
    let link_text = crate::i18n::localize("Get a key at everos.evermind.ai".into());
    let link = row()
        .key("memory-cloud-get")
        .role("button")
        .label(link_text.clone())
        .focusable(true)
        .mt(12.0)
        .on_press(|s: &mut State, tx: &mut rune::Tx| s.open_link("https://everos.evermind.ai", tx))
        .child(
            rune::rich(
                link_text.clone(),
                vec![rune::Span::new(0, link_text.len()).underline(color(MUTED))],
            )
            .font(TextStyle::new(11.5, 400.0).lh(19.55))
            .color(color(MUTED))
            .align(rune::Align::Center),
        );
    memory_solo_frame(
        page,
        memory_connect(
            "memory-cloud-panel",
            Some(&MEM_CLOUD_ICON),
            false,
            title,
            Some(sub),
            Some(row_el),
            note.into_iter().chain(std::iter::once(link)).collect(),
        ),
    )
}

/// EverMe selected but not connected yet: what stands in for the store and
/// the one check that reads it again.
fn memory_everme_panel(state: &State, page: MemoryPageLayout) -> El {
    let status = state
        .memory_stats
        .as_ref()
        .and_then(|stats| stats.everme_status.as_deref());
    let (title, detail) = match status {
        Some("unavailable") => (
            "Can't reach EverMe",
            "Check your connection. If you use local memory, make sure EverMe Desktop is running.",
        ),
        Some("disabled") => (
            "EverMe is disabled",
            "Enable the everme-memory plugin in Raven and restart the app.",
        ),
        Some("unauthorized") => (
            "Reconnect EverMe",
            "Run evercli plugin install raven in a terminal, then restart Raven.",
        ),
        _ => (
            "Connect EverMe",
            "Run evercli plugin install raven in a terminal, then restart Raven.",
        ),
    };
    let action = memory_mini(
        state,
        "memory-everme-recheck",
        "Check again",
        MemoryButtonKind::Go,
        true,
        State::recheck_memory,
    );
    memory_solo_frame(
        page,
        memory_none(
            "memory-everme-panel",
            Some(title),
            Some(detail),
            None,
            Some(action),
        ),
    )
}

/// The store was consulted but this page has nothing to read: the gateway's
/// note says where the memories live instead.
fn memory_note_panel(state: &State, page: MemoryPageLayout) -> El {
    let note = state
        .memory_stats
        .as_ref()
        .and_then(|stats| stats.note.as_deref())
        .unwrap_or("");
    memory_solo_frame(
        page,
        memory_none(
            "memory-note-panel",
            Some("Long-term memory is not connected"),
            Some(note),
            None,
            None,
        ),
    )
}

/// The memory store could not be read: the service's own sentence, and the
/// one retry that reads it again.
fn memory_error_panel(state: &State, detail: &str, page: MemoryPageLayout) -> El {
    let action = memory_mini(
        state,
        "memory-error-retry",
        "Retry",
        MemoryButtonKind::Go,
        true,
        State::recheck_memory,
    );
    memory_solo_frame(
        page,
        memory_none(
            "memory-error-panel",
            Some("Can't reach the memory service"),
            Some("Retry once it is back up."),
            Some(detail),
            Some(action),
        ),
    )
}

fn memory_switching_panel() -> El {
    memory_connect(
        "memory-switching",
        None,
        true,
        "Switching...",
        None,
        None,
        Vec::new(),
    )
}

fn memory_pager(state: &State) -> Option<El> {
    let query = state.memory_query.text.trim();
    let pages = state.memory_page_count();
    if state.memory_by_session {
        if state.memory_page == 1 && state.memory_next_page.is_none() {
            return None;
        }
    } else if !query.is_empty() || pages <= 1 {
        return None;
    }
    let position = if state.memory_by_session {
        shared_fill(
            "gui.mem.everme_page",
            "Page {p}",
            &[("p", &state.memory_page.to_string())],
        )
    } else {
        shared_fill(
            "gui.mem.page",
            "Page {p} of {n}",
            &[
                ("p", &state.memory_page.to_string()),
                ("n", &pages.to_string()),
            ],
        )
    };
    let next_enabled = !state.memory_busy
        && if state.memory_by_session {
            state.memory_next_page.is_some()
        } else {
            state.memory_page < pages
        };
    let prev_label = shared_word("gui.mem.prev", "Previous");
    let next_label = shared_word("gui.mem.next", "Next");
    Some(
        row()
            .key("memory-pager")
            .w_full()
            .center_y()
            .justify_between()
            .mt(4.0)
            .child(memory_mini(
                state,
                "memory-prev",
                prev_label.as_str(),
                MemoryButtonKind::Ghost,
                !state.memory_busy && state.memory_page > 1,
                |s: &mut State| s.memory_page_by(-1),
            ))
            .child(
                text(position.as_str())
                    .font(TextStyle::new(11.5, 400.0).lh(19.55))
                    .color(color(FAINT)),
            )
            .child(memory_mini(
                state,
                "memory-next",
                next_label.as_str(),
                MemoryButtonKind::Ghost,
                next_enabled,
                |s: &mut State| s.memory_page_by(1),
            )),
    )
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum MemorySideKind {
    Row,
    Stacked,
    Phone,
}

fn memory_lookup_switch(
    state: &State,
    lookup_title: &str,
    items: Vec<(&str, String, bool, bool, bool)>,
) -> El {
    let mut group = el()
        .key("memory-lookup")
        .role("group")
        .label(lookup_title.to_owned())
        .w_full()
        .grid_columns(&[
            rune::GridTrack::new(0.0, 1.0),
            rune::GridTrack::new(0.0, 1.0),
        ])
        .gap(2.0)
        .padding(2.0)
        .radius(9.0)
        .border_layout()
        .fill(color(SURFACE));
    for (key, title, selected, enabled, by_session) in items {
        let mut control = row()
            .key(key)
            .role("button")
            .label(title.clone())
            .checked(selected)
            .focusable(enabled)
            .disabled(!enabled)
            .min_w(0.0)
            .py(5.0)
            .px(4.0)
            .radius(7.0)
            .center()
            .fill(if selected {
                color(PAPER)
            } else {
                Color::TRANSPARENT
            })
            .child(
                text(title)
                    .font(TextStyle::new(11.5, 400.0).lh(17.25))
                    .color(color(if selected { TEXT } else { MUTED }))
                    .truncate(),
            );
        if selected {
            control = control.box_shadow(rune::Shadow {
                inset: true,
                ..shadow(0.0, 0.0, 1.0, color(LINE_SOFT))
            });
        } else if enabled {
            control = control.hover_fill(color(RAISED));
        }
        if enabled {
            control = control.on_press(move |s: &mut State| s.set_memory_by_session(by_session));
        }
        group = group.child(control);
    }
    let _ = state;
    group
}

fn memory_side_wait(width: f32) -> El {
    let txt_w = (width - 18.0).max(20.0);
    let mut wait = col().key("memory-list-wait").w_full().gap(1.0);
    for i in 0..7usize {
        let w1 = (46 + (i * 23) % 38) as f32 / 100.0 * txt_w;
        let w2 = (34 + (i * 17) % 30) as f32 / 100.0 * txt_w;
        wait = wait.child(
            row().w_full().center_y().px(9.0).py(8.0).child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(1.0)
                    .child(el().w(w1).h(11.0).radius(5.0).fill(color(TEXT).alpha(0.10)))
                    .child(el().w(w2).h(9.0).radius(5.0).fill(color(TEXT).alpha(0.10))),
            ),
        );
    }
    wait
}

fn memory_side(state: &State, width: f32, kind: MemorySideKind, max_height: Option<f32>) -> El {
    let narrow = kind == MemorySideKind::Phone;
    let items = state.memory_items.as_deref().unwrap_or(&[]);
    let query = state.memory_query.text.trim();
    let loading = state.memory_busy || state.memory_items.is_none();
    let list_w = (width
        - if kind == MemorySideKind::Row {
            27.0
        } else {
            26.0
        })
    .max(0.0);
    let mut side = col()
        .key("memory-side")
        .min_h(0.0)
        .gap(9.0)
        .padding(13.0)
        .clip_rounded(0.0)
        .border_layout();
    side = match kind {
        MemorySideKind::Row => side
            .w(width)
            .h_full()
            .shrink_by(0.0)
            .border_sides([0.0, 1.0, 0.0, 0.0], color(LINE_SOFT)),
        MemorySideKind::Stacked => side
            .w_full()
            .max_h(max_height.unwrap_or(f32::INFINITY))
            .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT)),
        MemorySideKind::Phone => side.w_full().grow(1.0),
    };
    side = side.child(
        text(crate::i18n::localize(
            memory_kind_hint(&state.memory_kind).to_owned(),
        ))
        .font(TextStyle::new(11.5, 400.0).lh(19.55))
        .color(color(FAINT))
        .wrap_anywhere()
        .mx(2.0),
    );
    let can_read_session = state
        .memory_stats
        .as_ref()
        .is_some_and(|stats| stats.backend.as_deref() == Some("everme"))
        && (state.memory_kind == "episode" || state.memory_kind == "agent_case");
    if can_read_session {
        let lookup_title = shared_word("gui.mem.everme_lookup", "Find memories by");
        let search_tab = shared_word("gui.mem.everme_search", "Search");
        let session_tab = shared_word("gui.mem.everme_session", "By session");
        side = side.child(memory_lookup_switch(
            state,
            lookup_title.as_str(),
            vec![
                (
                    "memory-lookup-search",
                    search_tab,
                    !state.memory_by_session,
                    true,
                    false,
                ),
                (
                    "memory-lookup-session",
                    session_tab,
                    state.memory_by_session,
                    true,
                    true,
                ),
            ],
        ));
    }
    let search_label = if state.memory_by_session {
        shared_word("gui.mem.everme_session_ph", "Raven session ID")
    } else {
        shared_word("gui.mem.search_ph", "Search this memory semantically...")
    };
    let mut search = text_input(&state.memory_query, TextStyle::new(13.0, 400.0).lh(19.5))
        .key("memory-search")
        .label(search_label.clone())
        .grow(1.0)
        .min_w(0.0)
        .h(30.0)
        .px(0.0)
        .color(color(TEXT))
        .fill(Color::TRANSPARENT)
        .placeholder(search_label, color(PH))
        .on_edit(|s: &mut State| &mut s.memory_query)
        .on_submit(|s: &mut State, _| s.search_memory());
    if state.memory_busy {
        search = search.disabled(true);
    }
    side = side.child(
        row()
            .w_full()
            .h(32.0)
            .center_y()
            .gap(9.0)
            .px(11.0)
            .radius(8.0)
            .border_layout()
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .focus_within_ring(1.0, -1.0, color(FOCUS_WARM))
            .child(glyph(&icons::SEARCH, 15.0, FAINT))
            .child(search),
    );
    if narrow && !loading && items.is_empty() && query.is_empty() && state.memory_note.is_none() {
        side = side.child(
            col()
                .key("memory-list")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .child(memory_empty_none(state)),
        );
    } else {
        let mut list = col().w_full().px(5.0).gap(1.0).pb(2.0);
        if items.is_empty() {
            if loading {
                list = list.child(memory_side_wait(list_w));
            } else if let Some(note) = state.memory_note.as_deref().filter(|note| !note.is_empty())
            {
                list = list.child(
                    plain(note, 12.5, 400.0, MUTED)
                        .wrap_anywhere()
                        .px(9.0)
                        .py(8.0),
                );
            } else if !query.is_empty() {
                let said = shared_fill(
                    "gui.mem.none_found",
                    "No memories match \"{q}\"",
                    &[("q", query)],
                );
                list = list.child(
                    col()
                        .w_full()
                        .items_center()
                        .gap(8.0)
                        .pt(30.0)
                        .px(12.0)
                        .pb(30.0)
                        .child(glyph(&icons::SEARCH, 18.0, FAINT))
                        .child(
                            text(said)
                                .font(TextStyle::new(12.5, 400.0).lh(18.75))
                                .color(color(FAINT))
                                .align(rune::Align::Center)
                                .wrap_anywhere(),
                        ),
                );
            }
        }
        for item in items {
            list = list.child(memory_row(state, item));
        }
        let mut viewport = col()
            .w(list_w + 10.0)
            .mx(-5.0)
            .min_h(0.0)
            .scroll(ScrollSpec::default());
        if kind == MemorySideKind::Stacked {
            viewport = viewport.shrink_by(1.0);
        } else {
            viewport = viewport.grow(1.0);
        }
        side = side.child(page_scroll(viewport.child(list), "memory-list"));
        if let Some(pager) = memory_pager(state) {
            side = side.child(pager);
        }
        if !state.memory_by_session && !items.is_empty() {
            let total = state.memory_total.to_string();
            let said = if !query.is_empty() {
                shared_fill("gui.mem.n_hits", "{n} matches", &[("n", &total)])
            } else {
                shared_fill("gui.mem.n_total", "{n} total", &[("n", &total)])
            };
            side = side.child(
                row()
                    .key("memory-count")
                    .role("status")
                    .w_full()
                    .mx(2.0)
                    .mt(-3.0)
                    .child(
                        text(said)
                            .font(TextStyle::new(11.5, 400.0).lh(19.55))
                            .color(color(FAINT))
                            .wrap_anywhere(),
                    ),
            );
        }
    }
    side
}

fn memory_empty_none(state: &State) -> El {
    let everme = state
        .memory_stats
        .as_ref()
        .is_some_and(|stats| stats.backend.as_deref() == Some("everme"));
    if everme && state.memory_kind != "profile" {
        memory_none(
            "memory-empty",
            None,
            Some(if state.memory_by_session {
                "Enter the Raven session ID used to save the conversation."
            } else {
                "Enter a topic to search EverMe."
            }),
            None,
            None,
        )
    } else {
        memory_none(
            "memory-empty",
            Some("No memories yet"),
            Some("They build up as you work with Raven."),
            None,
            None,
        )
    }
}

fn memory_profile_pane(item: &MemoryItem, scrollable: bool) -> El {
    let data = item.profile_data.clone().unwrap_or_default();
    let mut pane = col()
        .key("memory-profile-pane")
        .w_full()
        .min_w(0.0)
        .child(memory_profile_card(&data));
    if scrollable {
        pane = col()
            .key("memory-profile-pane")
            .w_full()
            .grow(1.0)
            .min_w(0.0)
            .min_h(0.0)
            .scroll(ScrollSpec::default())
            .child(memory_profile_card(&data))
            .scroll_bar_styled(overlay_bar());
    }
    pane
}

fn memory_main(state: &State, items: &[MemoryItem], query: &str) -> (El, bool) {
    let loading = state.memory_busy || state.memory_items.is_none();
    if state.memory_kind == "profile" {
        return match items.first() {
            Some(item) => (memory_profile_pane(item, false), true),
            None if loading => (col().w_full().grow(1.0), false),
            None => (memory_empty_none(state), false),
        };
    }
    if let Some(item) = state
        .memory_selected
        .as_deref()
        .and_then(|id| items.iter().find(|item| item.id == id))
    {
        return (memory_detail(item), true);
    }
    if items.is_empty() && query.is_empty() && !loading {
        return (memory_empty_none(state), false);
    }
    if items.is_empty() && loading {
        return (col().w_full().grow(1.0), false);
    }
    (
        memory_none(
            "memory-pick",
            None,
            Some("Pick a memory on the left"),
            None,
            None,
        ),
        false,
    )
}

fn memory_phone_body(state: &State, items: &[MemoryItem], _query: &str, width: f32) -> El {
    if state.memory_kind == "profile" {
        return match items.first() {
            Some(item) => memory_profile_pane(item, true),
            None if state.memory_busy || state.memory_items.is_none() => col().w_full().grow(1.0),
            None => memory_empty_none(state),
        };
    }
    if let Some(item) = state
        .memory_selected
        .as_deref()
        .and_then(|id| items.iter().find(|item| item.id == id))
    {
        return col()
            .key("memory-detail-pane")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(8.0)
            .child(row().w_full().child(button(
                "memory-back",
                "Back",
                false,
                true,
                State::clear_memory_selection,
            )))
            .child(
                col()
                    .w_full()
                    .grow(1.0)
                    .min_h(0.0)
                    .scroll(ScrollSpec::default())
                    .child(memory_detail(item))
                    .scroll_bar_styled(overlay_bar()),
            );
    }
    memory_side(state, width, MemorySideKind::Phone, None)
}

fn memory_page(state: &State, layout: Layout) -> El {
    let usable_width = (layout.width - layout.safe_left - layout.safe_right).max(0.0);
    let page = memory_page_layout(usable_width, layout.visible_height());
    let padding = page.page_padding();
    let content_width = (usable_width - padding[1] - padding[3]).max(0.0);
    let viewport_h = layout.visible_height();
    let pane = memory_pane(
        state.memory_stats.as_ref(),
        state.memory_cloud_rejected,
        state.memory_cloud_editing,
        state.memory_switching,
        state.memory_error.is_some(),
    );
    let mut panel = col()
        .w_full()
        .pt(padding[0])
        .pr(padding[1])
        .pb(padding[2])
        .pl(padding[3])
        .gap(page.gap())
        .fill(color(PAGE));
    if page.phone {
        panel = panel.key("memory-page").h_full();
    } else {
        panel = panel.min_h(viewport_h);
    }
    let close = ghost_icon(
        "memory-close",
        &icons::CLOSE,
        &shared_word("gui.close", "Close"),
        &shared_word("gui.close", "Close"),
        true,
        State::close_memory,
    );
    let title_text = shared_word("gui.page.memory", "Memory");
    let switch_width = 320.0_f32.min(content_width);
    if page.phone {
        let mut header = col().w_full().gap(12.0).child(
            row()
                .w_full()
                .min_h(33.0)
                .center_y()
                .justify_between()
                .gap(12.0)
                .child(
                    label(title_text.as_str(), FS_PAGE, 600.0, TEXT)
                        .font(TextStyle::new(FS_PAGE, 600.0).lh(27.0))
                        .self_start()
                        .mt(3.0),
                )
                .child(close),
        );
        if let Some(switch) = memory_source_switch(state, switch_width) {
            header = header.child(switch.self_end());
        }
        panel = panel.child(header);
    } else {
        let mut header = row()
            .w_full()
            .min_h(33.0)
            .flex_wrap()
            .center_y()
            .justify_between()
            .gap(12.0)
            .child(
                label(title_text.as_str(), FS_PAGE, 600.0, TEXT)
                    .font(TextStyle::new(FS_PAGE, 600.0).lh(27.0))
                    .self_start()
                    .mt(3.0),
            );
        let mut end = row().center_y().gap(12.0).shrink_by(0.0);
        if let Some(switch) = memory_source_switch(state, switch_width) {
            end = end.child(switch);
        }
        end = end.child(close);
        header = header.child(end);
        panel = panel.child(header);
    }
    let cloud_change = pane == MemoryPane::Store
        && state.memory_stats.as_ref().is_some_and(|stats| {
            stats.backend.as_deref() == Some("everos-cloud")
                && stats.cloud_key_set
                && !state.memory_cloud_rejected
        });
    let show_notes =
        state.memory_switch_notice.is_some() || state.memory_switch_error.is_some() || cloud_change;
    if show_notes {
        let mut notes = col().w_full().items_end().gap(2.0).mt(-10.0);
        if let Some(notice) = &state.memory_switch_notice {
            notes = notes.child(
                row().key("memory-switch-notice").role("status").child(
                    text(notice.as_str())
                        .font(TextStyle::new(11.5, 400.0).lh(19.55))
                        .color(color(FAINT))
                        .align(rune::Align::End)
                        .wrap_anywhere()
                        .max_w(420.0),
                ),
            );
        }
        if let Some(error) = &state.memory_switch_error {
            notes = notes.child(
                row().key("memory-switch-error").role("alert").child(
                    text(error.as_str())
                        .font(TextStyle::new(11.5, 400.0).lh(19.55))
                        .color(color(CLAY))
                        .align(rune::Align::End)
                        .wrap_anywhere()
                        .max_w(420.0),
                ),
            );
        }
        if cloud_change {
            let label_text = crate::i18n::localize("Change key".into());
            notes = notes.child(
                row()
                    .key("memory-cloud-change")
                    .role("button")
                    .label(label_text.clone())
                    .focusable(!state.memory_cloud_busy)
                    .disabled(state.memory_cloud_busy)
                    .hover_group_pointer()
                    .on_press(State::edit_memory_cloud_key)
                    .child(
                        rune::rich(
                            label_text.clone(),
                            vec![rune::Span::new(0, label_text.len()).underline(color(FAINT))],
                        )
                        .font(TextStyle::new(11.5, 400.0).lh(17.25))
                        .color(color(FAINT))
                        .group_color(color(MUTED)),
                    ),
            );
        }
        panel = panel.child(notes);
    }
    if state.memory_switch_confirm.is_some() {
        let mut text_col = col()
            .min_w(0.0)
            .gap(2.0)
            .child(label("A session is in progress", 13.0, 600.0, TEXT))
            .child(
                label(
                    "Long-term memory switches when that turn finishes. Continue?",
                    12.0,
                    400.0,
                    MUTED,
                )
                .wrap_anywhere(),
            );
        if page.phone {
            text_col = text_col.w_full();
        } else {
            text_col = text_col.grow(1.0);
        }
        let go = button(
            "memory-switch-go",
            "Switch anyway",
            true,
            true,
            State::confirm_memory_backend,
        );
        let cancel = button(
            "memory-switch-cancel",
            "Cancel",
            false,
            true,
            State::cancel_memory_backend,
        );
        let confirm = if page.phone {
            col()
                .key("memory-switch-confirm")
                .w_full()
                .gap(8.0)
                .child(text_col)
                .child(row().w_full().gap(8.0).child(go).child(cancel))
        } else {
            row()
                .key("memory-switch-confirm")
                .w_full()
                .center_y()
                .gap(10.0)
                .child(text_col)
                .child(go)
                .child(cancel)
        };
        panel = panel.child(confirm);
    }
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    panel = panel.child(memory_hero(state, pane, page, content_width));
    match pane {
        MemoryPane::LocalStart => {
            panel = panel.child(memory_local_panel(state, page));
            return memory_page_frame(panel, page, viewport_h);
        }
        MemoryPane::CloudKey => {
            panel = panel.child(memory_cloud_panel(state, page));
            return memory_page_frame(panel, page, viewport_h);
        }
        MemoryPane::EverMeSetup => {
            panel = panel.child(memory_everme_panel(state, page));
            return memory_page_frame(panel, page, viewport_h);
        }
        MemoryPane::Note => {
            panel = panel.child(memory_note_panel(state, page));
            return memory_page_frame(panel, page, viewport_h);
        }
        MemoryPane::Error => {
            panel = panel.child(memory_error_panel(
                state,
                state.memory_error.as_deref().unwrap_or(""),
                page,
            ));
            return memory_page_frame(panel, page, viewport_h);
        }
        MemoryPane::Switching | MemoryPane::Store => {}
    }
    let items = state.memory_items.as_deref().unwrap_or(&[]);
    let query = state.memory_query.text.trim();
    if page.phone {
        if pane == MemoryPane::Switching {
            return panel.child(memory_switching_panel());
        }
        return panel.child(memory_phone_body(state, items, query, content_width));
    }
    let solo = state.memory_kind == "profile";
    let (main_content, scroll_main) = if pane == MemoryPane::Switching {
        (memory_switching_panel(), false)
    } else {
        memory_main(state, items, query)
    };
    let main_pad = if solo {
        page.solo_padding()
    } else {
        page.main_padding()
    };
    let main = if scroll_main {
        col()
            .key("memory-main")
            .grow(1.0)
            .min_w(0.0)
            .min_h(0.0)
            .self_stretch()
            .scroll(ScrollSpec::default())
            .child(
                col()
                    .w_full()
                    .min_w(0.0)
                    .pt(main_pad[0])
                    .pr(main_pad[1])
                    .pb(main_pad[2])
                    .pl(main_pad[3])
                    .child(main_content),
            )
            .scroll_bar_styled(overlay_bar())
    } else {
        col()
            .key("memory-main")
            .grow(1.0)
            .min_w(0.0)
            .min_h(0.0)
            .self_stretch()
            .pt(main_pad[0])
            .pr(main_pad[1])
            .pb(main_pad[2])
            .pl(main_pad[3])
            .child(main_content)
    };
    let mut body = if page.stacked { col() } else { row() };
    body = body
        .key("memory-pane")
        .w_full()
        .grow(1.0)
        .min_h(MEMORY_TWO_PANE_MIN)
        .gap(0.0)
        .radius(14.0)
        .clip_rounded(14.0)
        .border_layout()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(LINE));
    if !solo {
        let side_width = if page.stacked {
            content_width
        } else {
            ((content_width - 2.0) * 0.45).min(372.0)
        };
        let side_kind = if page.stacked {
            MemorySideKind::Stacked
        } else {
            MemorySideKind::Row
        };
        body = body.child(memory_side(
            state,
            side_width,
            side_kind,
            Some(layout.height * 0.38),
        ));
    }
    body = body.child(main);
    panel = panel.child(body);
    memory_page_frame(panel, page, viewport_h)
}

fn memory_page_frame(panel: El, page: MemoryPageLayout, _viewport_h: f32) -> El {
    if page.phone {
        return panel;
    }
    page_scroll(
        col()
            .w_full()
            .h_full()
            .scroll(ScrollSpec::default())
            .child(panel),
        "memory-page",
    )
}

/// The agents a fresh instance can be made of. Only an agent that keeps a
/// conversation is offered: against a stateless one every turn starts over.
fn instance_new_row(state: &State) -> El {
    let mut panel = col().key("instance-new").w_full().gap(4.0);
    if !state.subagent_instance_new_open {
        return panel.child(caption_button(
            "instance-new-toggle",
            "New instance",
            true,
            State::toggle_subagent_instance_new,
        ));
    }
    let addressable: Vec<&ExtAgentRow> = state
        .extagents_rows
        .as_ref()
        .map(|rows| {
            rows.iter()
                .filter(|agent| crate::app::agent_addressable(agent))
                .collect()
        })
        .unwrap_or_default();
    let mut list = col()
        .key("instance-new-list")
        .w_full()
        .max_h(200.0)
        .scroll(ScrollSpec::default())
        .gap(4.0);
    if addressable.is_empty() {
        list = list.child(label(
            "No agent on the roster can hold a conversation.",
            11.5,
            450.0,
            MUTED,
        ));
    }
    for agent in addressable {
        let name = agent.name.clone();
        let starting = state.subagent_instance_starting.as_deref() == Some(name.as_str());
        let hint = crate::i18n::shared_fill("gui.ws.instance_new_hint", &[("name", &name)]);
        let start = caption_button(&format!("instance-new-{name}"), "Start", !starting, {
            let name = name.clone();
            move |s: &mut State| s.create_subagent_instance(&name)
        })
        .label(hint.clone())
        .help(hint);
        let mut entry = col()
            .key(format!("instance-new-entry-{name}"))
            .w_full()
            .gap(2.0)
            .child(
                row()
                    .w_full()
                    .gap(8.0)
                    .child(label(name.as_str(), 12.0, 450.0, TEXT).grow(1.0).truncate())
                    .child(start),
            );
        if let Some((failed_agent, why)) = state.subagent_instance_start_fail.as_ref()
            && failed_agent == &name
        {
            let said =
                crate::i18n::shared_fill("gui.ws.instance_new_fail", &[("why", why.as_str())]);
            entry = entry.child(
                label(said.as_str(), 11.0, 450.0, CLAY)
                    .key(format!("instance-new-fail-{name}"))
                    .wrap_anywhere(),
            );
        }
        list = list.child(entry);
    }
    panel = panel.child(list);
    panel.child(caption_button(
        "instance-new-close",
        "Cancel",
        true,
        State::toggle_subagent_instance_new,
    ))
}

/// How long the turn an instance is answering has been running. The turn's
/// own start is what the server publishes, and only while there is a turn.
fn instance_turn_clock_title(clock: &str) -> String {
    crate::i18n::shared_fill("gui.ws.instance_turn_elapsed", &[("d", clock)])
}

fn instance_turn_clock(instance: &InstanceRow) -> Option<String> {
    let began = instance.turn_started_at_ms?;
    if began == 0 {
        return None;
    }
    let now = crate::clock::now_ms();
    if now <= began {
        return None;
    }
    let elapsed = now - began;
    if elapsed < 1000 {
        return None;
    }
    Some(crate::clock::duration_text(elapsed))
}

fn instance_mode_name(reply: &SubagentInstanceModeReply, id: &str) -> String {
    reply
        .available_modes
        .iter()
        .find(|mode| mode.id == id)
        .map(|mode| {
            mode.name
                .clone()
                .filter(|name| !name.trim().is_empty())
                .unwrap_or_else(|| mode.id.clone())
        })
        .unwrap_or_else(|| id.to_owned())
}

fn instance_mode_chip(state: &State, agent: &str, handle: &str, _pane_id: u64) -> Option<El> {
    let key = (agent.to_owned(), handle.to_owned());
    let reply = state.instance_modes.get(&key)?;
    if reply.available_modes.is_empty() {
        return None;
    }
    let auto = reply.mode.is_none();
    let showing = if auto {
        reply.inherited.as_deref()
    } else {
        reply.mode.as_deref()
    };
    let shown = showing
        .map(|id| instance_mode_name(reply, id))
        .unwrap_or_else(|| shared_word("gui.imode.auto", "Auto"));
    let title = shared_word("gui.imode.title", "Mode");
    let tip = if auto {
        shared_word(
            "gui.imode.auto_tip",
            "Following the session. Click to give this instance its own mode.",
        )
    } else {
        shared_word(
            "gui.imode.set_tip",
            "This instance's own mode, set apart from the session.",
        )
    };
    let open = state.instance_mode_open.as_ref() == Some(&key);
    let chip_key = format!("instance-mode-toggle-{agent}-{handle}");
    let (agent, handle) = (agent.to_owned(), handle.to_owned());
    Some(
        row()
            .key(chip_key)
            .role("button")
            .label(format!("{title}: {shown}"))
            .help(tip)
            .focusable(true)
            .h(24.0)
            .px(8.0)
            .center_y()
            .gap(4.0)
            .radius(7.0)
            .fill(color(if open { SELECTED } else { PANEL }))
            .border_sides([1.0; 4], color(RULE))
            .hover_fill(color(WASH))
            .child(label(shown, 11.0, 550.0, MUTED).max_w(185.0).truncate())
            .on_press(move |s: &mut State| s.toggle_instance_mode_list(&agent, &handle)),
    )
}

fn instance_model_chip(state: &State, agent: &str, handle: &str, _pane_id: u64) -> Option<El> {
    let key = (agent.to_owned(), handle.to_owned());
    let reply = state.instance_models.get(&key)?;
    if reply.available_models.is_empty() {
        return None;
    }
    let own = reply.model.is_none();
    let shown = match reply.model.as_deref() {
        Some(model) => reply
            .available_models
            .iter()
            .find(|choice| choice.value == model)
            .map(|choice| choice.name.clone())
            .unwrap_or_else(|| model.to_owned()),
        None => shared_word("gui.imodel.agent", "Agent's own"),
    };
    let title = shared_word("gui.imodel.title", "Model");
    let tip = if own {
        shared_word(
            "gui.imodel.agent_tip",
            "Answering with whatever this agent chose. Click to give this instance its own model.",
        )
    } else {
        shared_word(
            "gui.imodel.set_tip",
            "This instance's own model, from its next turn on.",
        )
    };
    let open = state.instance_model_open.as_ref() == Some(&key);
    let chip_key = format!("instance-model-toggle-{agent}-{handle}");
    let (agent, handle) = (agent.to_owned(), handle.to_owned());
    Some(
        row()
            .key(chip_key)
            .role("button")
            .label(format!("{title}: {shown}"))
            .help(tip)
            .focusable(true)
            .h(24.0)
            .px(8.0)
            .center_y()
            .gap(4.0)
            .radius(7.0)
            .fill(color(if open { SELECTED } else { PANEL }))
            .border_sides([1.0; 4], color(RULE))
            .hover_fill(color(WASH))
            .child(label(shown, 11.0, 550.0, MUTED).max_w(185.0).truncate())
            .on_press(move |s: &mut State| s.toggle_instance_model_list(&agent, &handle)),
    )
}

fn instance_mode_menu(state: &State, agent: &str, handle: &str) -> Option<El> {
    let key = (agent.to_owned(), handle.to_owned());
    if state.instance_mode_open.as_ref() != Some(&key) {
        return None;
    }
    let reply = state.instance_modes.get(&key)?;
    let auto_word = shared_word("gui.imode.auto", "Auto");
    let inherited = reply
        .inherited
        .as_deref()
        .map(|id| instance_mode_name(reply, id))
        .unwrap_or_else(|| shared_word("gui.imode.agent_default", "The agent's own default"));
    let auto_label = dotted(&auto_word, &inherited);
    let mut list = col()
        .key("instance-mode-list")
        .w_full()
        .max_h(200.0)
        .scroll(ScrollSpec::default())
        .padding(6.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .gap(2.0);
    let (auto_agent, auto_handle) = (agent.to_owned(), handle.to_owned());
    let selected_auto = reply.mode.is_none();
    list = list.child(
        row()
            .key("instance-mode-auto")
            .role("button")
            .label(auto_label.as_str())
            .focusable(true)
            .w_full()
            .h(28.0)
            .px(8.0)
            .center_y()
            .radius(6.0)
            .fill(if selected_auto {
                color(SELECTED)
            } else {
                Color::TRANSPARENT
            })
            .hover_fill(color(WASH))
            .child(
                label(auto_label.as_str(), 12.0, 450.0, TEXT)
                    .grow(1.0)
                    .truncate(),
            )
            .on_press(move |s: &mut State| {
                s.set_subagent_instance_mode(&auto_agent, &auto_handle, None)
            }),
    );
    for mode in &reply.available_modes {
        let id = mode.id.clone();
        let title = mode
            .name
            .clone()
            .filter(|name| !name.trim().is_empty())
            .unwrap_or_else(|| id.clone());
        let selected = reply.mode.as_deref() == Some(mode.id.as_str());
        let (row_agent, row_handle) = (agent.to_owned(), handle.to_owned());
        list = list.child(
            row()
                .key(format!("instance-mode-{id}"))
                .role("button")
                .label(title.as_str())
                .help(mode.description.clone().unwrap_or_default())
                .focusable(true)
                .w_full()
                .h(28.0)
                .px(8.0)
                .center_y()
                .radius(6.0)
                .fill(if selected {
                    color(SELECTED)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(WASH))
                .child(
                    label(title.as_str(), 12.0, 450.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .on_press(move |s: &mut State| {
                    s.set_subagent_instance_mode(&row_agent, &row_handle, Some(id.clone()))
                }),
        );
    }
    Some(list)
}

fn instance_model_menu(state: &State, agent: &str, handle: &str) -> Option<El> {
    let key = (agent.to_owned(), handle.to_owned());
    if state.instance_model_open.as_ref() != Some(&key) {
        return None;
    }
    let reply = state.instance_models.get(&key)?;
    let own_word = shared_word("gui.imodel.agent", "Agent's own");
    let selected_own = reply.model.is_none();
    let mut list = col()
        .key("instance-model-list")
        .w_full()
        .max_h(200.0)
        .scroll(ScrollSpec::default())
        .padding(6.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .gap(2.0);
    let (own_agent, own_handle) = (agent.to_owned(), handle.to_owned());
    list = list.child(
        row()
            .key("instance-model-agent")
            .role("button")
            .label(own_word.as_str())
            .focusable(true)
            .w_full()
            .h(28.0)
            .px(8.0)
            .center_y()
            .radius(6.0)
            .fill(if selected_own {
                color(SELECTED)
            } else {
                Color::TRANSPARENT
            })
            .hover_fill(color(WASH))
            .child(
                label(own_word.as_str(), 12.0, 450.0, TEXT)
                    .grow(1.0)
                    .truncate(),
            )
            .on_press(move |s: &mut State| {
                s.set_subagent_instance_model(&own_agent, &own_handle, None)
            }),
    );
    for choice in &reply.available_models {
        let value = choice.value.clone();
        let title = if choice.name.trim().is_empty() {
            value.clone()
        } else {
            choice.name.clone()
        };
        let selected = reply.model.as_deref() == Some(choice.value.as_str());
        let (row_agent, row_handle) = (agent.to_owned(), handle.to_owned());
        list = list.child(
            row()
                .key(format!("instance-model-{value}"))
                .role("button")
                .label(title.as_str())
                .focusable(true)
                .w_full()
                .h(28.0)
                .px(8.0)
                .center_y()
                .radius(6.0)
                .fill(if selected {
                    color(SELECTED)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(WASH))
                .child(
                    label(title.as_str(), 12.0, 450.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .on_press(move |s: &mut State| {
                    s.set_subagent_instance_model(&row_agent, &row_handle, Some(value.clone()))
                }),
        );
    }
    Some(list)
}

fn instance_queued_text(item: &crate::app::InstanceQueued) -> String {
    if !item.text.trim().is_empty() {
        return item.text.clone();
    }
    let heading = crate::app::attachment_note_word();
    let files = item
        .media
        .iter()
        .map(|path| format!("- {path}"))
        .collect::<Vec<_>>()
        .join("\n");
    format!("{heading}\n{files}")
}

/// The messages waiting behind the turn an instance is answering.
fn instance_queue_view(state: &State, agent: &str, handle: &str, key: &str) -> Option<El> {
    let queued = state.instance_queued(agent, handle);
    if queued.is_empty() {
        return None;
    }
    let title = crate::i18n::localize("Queued messages".into());
    let remove_title = shared_word("gui.q.remove", "Remove");
    let mut list = col()
        .key(format!("{key}-queue"))
        .role("group")
        .label(title)
        .w_full()
        .max_h(86.0)
        .scroll(ScrollSpec::default())
        .gap(4.0)
        .mb(8.0);
    for (index, item) in queued.iter().enumerate() {
        let remove_index = index;
        let remove_agent = agent.to_owned();
        let remove_handle = handle.to_owned();
        let text = instance_queued_text(item);
        list = list.child(
            row()
                .key(format!("{key}-queue-{index}"))
                .w_full()
                .min_h(28.0)
                .pl(9.0)
                .pr(7.0)
                .py(4.0)
                .gap(8.0)
                .center_y()
                .radius(8.0)
                .fill(color(RAISED))
                .child(
                    label(text.as_str(), 11.5, 450.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(
                    row()
                        .key(format!("{key}-queue-remove-{index}"))
                        .role("button")
                        .label(remove_title.clone())
                        .help(remove_title.clone())
                        .focusable(true)
                        .size(20.0, 20.0)
                        .center()
                        .radius(5.0)
                        .hover_fill(color(WASH))
                        .child(glyph(&icons::CLOSE, 11.0, FAINT))
                        .on_press(move |s: &mut State| {
                            s.remove_queued_instance(&remove_agent, &remove_handle, remove_index)
                        }),
                ),
        );
    }
    Some(list)
}

/// The files one instance is about to receive with its next message: the
/// path being typed, the files waiting, and the way out of them.
fn instance_attach_view(state: &State, agent: &str, handle: &str, key: &str) -> Option<El> {
    let entry = state
        .instance_attach
        .get(&(agent.to_owned(), handle.to_owned()));
    let open = entry.is_some_and(|entry| entry.open);
    let files = entry.map(|entry| entry.files.clone()).unwrap_or_default();
    if !open && files.is_empty() {
        return None;
    }
    let mut tray = col().key(format!("{key}-attach-tray")).w_full().gap(4.0);
    if open {
        let path_input = text_input(
            &entry.map(|entry| entry.input.clone()).unwrap_or_default(),
            TextStyle::new(12.5, 450.0).lh(18.0),
        )
        .key(format!("{key}-attach-path"))
        .label(crate::i18n::tr("Attachment path"))
        .w_full()
        .h(32.0)
        .px(8.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::tr("File path on the gateway host"),
            color(MUTED),
        )
        .on_edit({
            let agent = agent.to_owned();
            let handle = handle.to_owned();
            move |s: &mut State| {
                &mut s
                    .instance_attach
                    .entry((agent.clone(), handle.clone()))
                    .or_default()
                    .input
            }
        })
        .on_submit({
            let agent = agent.to_owned();
            let handle = handle.to_owned();
            move |s: &mut State, _| s.add_instance_attachment(&agent, &handle)
        });
        tray = tray.child(path_input);
        tray = tray.child(
            row()
                .w_full()
                .justify_end()
                .gap(6.0)
                .child(button(
                    &format!("{key}-attach-cancel"),
                    "Cancel",
                    false,
                    true,
                    {
                        let agent = agent.to_owned();
                        let handle = handle.to_owned();
                        move |s: &mut State| s.toggle_instance_attach(&agent, &handle)
                    },
                ))
                .child(button(&format!("{key}-attach-add"), "Add", true, true, {
                    let agent = agent.to_owned();
                    let handle = handle.to_owned();
                    move |s: &mut State| s.add_instance_attachment(&agent, &handle)
                })),
        );
    }
    if !files.is_empty() {
        let mut list = col().w_full().gap(3.0);
        for (index, path) in files.iter().enumerate() {
            let remove_index = index;
            list = list.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .child(
                        mono_label(path.as_str(), 11.5, 450.0, MUTED)
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    )
                    .child(button(
                        &format!("{key}-attach-remove-{index}"),
                        "Remove",
                        false,
                        true,
                        {
                            let agent = agent.to_owned();
                            let handle = handle.to_owned();
                            move |s: &mut State| {
                                s.remove_instance_attachment(&agent, &handle, remove_index)
                            }
                        },
                    )),
            );
        }
        tray = tray.child(list);
    }
    Some(tray)
}

/// One turn of one instance's conversation.
fn instance_turn_row(state: &State, turn: &DirectTurn, index: usize) -> El {
    let role = if turn.role.is_empty() {
        "message"
    } else {
        turn.role.as_str()
    };
    if role == "user" {
        let (body, attachments) = split_attachments(&turn.content);
        let mut column = col()
            .key(format!("instance-turn-{index}"))
            .w_full()
            .items_end()
            .gap(4.0);
        if !attachments.is_empty() {
            let mut tray = row().flex_wrap().gap(4.0);
            for path in &attachments {
                let name = path.rsplit('/').next().unwrap_or(path).to_owned();
                tray = tray.child(
                    row()
                        .h(22.0)
                        .px(7.0)
                        .center()
                        .radius(6.0)
                        .fill(color(RAISED))
                        .border_sides([1.0; 4], color(RULE))
                        .child(label(name, 11.0, 500.0, MUTED).truncate()),
                );
            }
            column = column.child(tray);
        }
        if !body.trim().is_empty() {
            column = column.child(
                col()
                    .max_w_frac(BUBBLE_MAX)
                    .px(12.0)
                    .py(8.0)
                    .radius(CARD_R)
                    .fill(color(BUBBLE_ME))
                    .child(
                        text(body.trim().to_owned())
                            .font(TextStyle::new(FS_BODY, 400.0).lh(BODY_LINE))
                            .color(color(BUBBLE_ME_FG))
                            .wrap_anywhere()
                            .selectable(true),
                    ),
            );
        }
        return column;
    }
    let mut panel = col()
        .key(format!("instance-turn-{index}"))
        .w_full()
        .gap(6.0);
    if let Some(thought) = &turn.reasoning_content
        && !thought.trim().is_empty()
    {
        let thought_word = shared_word("gui.think.label", "Thought");
        panel = panel.child(
            col()
                .w_full()
                .padding(9.0)
                .radius(8.0)
                .fill(color(RAISED))
                .border_sides([1.0; 4], color(RULE))
                .gap(4.0)
                .child(label(thought_word.as_str(), 10.5, 600.0, MUTED))
                .child(
                    label(thought.as_str(), 11.5, 450.0, MUTED)
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
    }
    if !turn.content.trim().is_empty() {
        let kit = raven_kit(light_mode());
        let body = Markdown::new(&turn.content)
            .key(format!("instance-markdown-{index}"))
            .selectable(true)
            .wrap_code(true)
            .render(&prose(&kit));
        panel = panel.child(
            col()
                .w_full()
                .padding(12.0)
                .radius(CARD_R)
                .fill(color(CARD_GLASS))
                .box_shadow(glass_edge())
                .box_shadow(glass_rim())
                .box_shadow(glass_shadow())
                .child(body),
        );
    }
    for call in &turn.tool_calls {
        panel = panel.child(
            row()
                .w_full()
                .center_y()
                .gap(6.0)
                .child(glyph(&icons::AGENTS, 13.0, CHAT_QUIET))
                .child(
                    label(
                        crate::i18n::fill("Called {name}", &[("name", call.name.as_str())])
                            .as_str(),
                        12.0,
                        450.0,
                        MUTED,
                    )
                    .truncate(),
                ),
        );
    }
    if role == "tool" && turn.tool_calls.is_empty() && turn.content.trim().is_empty() {
        panel = panel.child(label(role, 10.5, 600.0, MUTED));
    } else if role != "assistant" && role != "tool" {
        panel = panel.child(label(role, 10.5, 600.0, MUTED));
    }
    if turn.interrupted {
        panel = panel.child(label("This turn was interrupted.", 10.5, 500.0, ERROR));
    }
    if turn.live {
        panel = panel.child(label("running", 10.5, 500.0, GOLD));
    }
    let _ = state;
    panel
}

fn agent_copy_button(key: &str, text: String, copied: bool) -> El {
    let title = if copied { "Copied" } else { "Copy" };
    let ink = if copied { GREEN } else { MUTED };
    row()
        .key(key)
        .role("button")
        .label(crate::i18n::localize(title.into()))
        .focusable(true)
        .h(24.0)
        .px(8.0)
        .gap(5.0)
        .radius(6.0)
        .hover_fill(color(WASH))
        .child(glyph(
            if copied { &icons::TICK } else { &icons::COPY },
            12.0,
            ink,
        ))
        .child(label(title, 11.0, 550.0, ink))
        .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
            let shown = text.clone();
            tx.copy_then(
                text.clone(),
                move |s: &mut State, res: Result<(), rune::CopyError>, tx: &mut rune::Tx| {
                    if res.is_ok() {
                        s.agent_copied = Some(shown.clone());
                        s.agent_copied_at = Some(s.clock_s);
                        tx.wake_after_key(
                            rune::WakeKey::new(1),
                            std::time::Duration::from_millis(2100),
                        );
                    }
                },
            );
        })
}

/// Why a machine was not registered, as the page says it: the reader's own
/// words for the kind, with the server's sentence under it.

#[cfg(test)]
mod composer_tests;

/// The code's place, drawn before there is a code: the reader sees where it
/// will appear, and what brings it.
fn channel_qr_code(state: &State, phase: ChannelQrPhase, image: Option<&Pixels>) -> El {
    let mut panel = col()
        .key("channel-qr-code")
        .w_full()
        .gap(8.0)
        .center()
        .padding(12.0)
        .radius(8.0)
        .fill(color(BASE));
    match phase {
        ChannelQrPhase::Scan => {
            if let Some(pixels) = image {
                let alt = shared_word("gui.conn.qr_alt", "Sign-in code");
                panel = panel.child(
                    el().role("img")
                        .label(alt)
                        .w(180.0)
                        .h(180.0)
                        .pixels_fit(pixels, SurfaceFit::Fit),
                );
            }
            panel = panel.child(label(
                shared_word("gui.conn.qr_scan", "Scan with the app on your phone").as_str(),
                12.0,
                500.0,
                MUTED,
            ));
        }
        ChannelQrPhase::Done => {
            panel = panel.child(label(
                shared_word("gui.conn.qr_done", "Signed in").as_str(),
                13.0,
                600.0,
                GREEN,
            ));
        }
        ChannelQrPhase::NoCode => {
            panel = panel.child(label(
                shared_word(
                    "gui.conn.qr_noenc",
                    "Couldn't draw the code. Reinstalling Raven fixes this.",
                )
                .as_str(),
                12.0,
                500.0,
                MUTED,
            ));
        }
        ChannelQrPhase::Down => {
            let _ = state;
            panel = panel.child(label(
                shared_word("gui.conn.qr_idle", "The code appears here").as_str(),
                12.0,
                500.0,
                MUTED,
            ));
        }
        ChannelQrPhase::Waiting => {
            panel = panel.child(label(
                shared_word("gui.conn.qr_wait", "Getting a code...").as_str(),
                12.0,
                500.0,
                MUTED,
            ));
        }
    }
    panel
}

/// One of the three steps: a mark that says whether it is behind the reader
/// or still ahead.
fn channel_qr_step(number: &str, done: bool, current: bool, title: &str, sub: Option<&str>) -> El {
    let ink = if done {
        GREEN
    } else if current {
        TEXT
    } else {
        MUTED
    };
    let mut step = col().grow(1.0).min_w(0.0).gap(2.0);
    step = step.child(label(title, 12.0, 600.0, ink));
    if let Some(text) = sub {
        step = step.child(label(text, 11.0, 450.0, MUTED));
    }
    row()
        .key(format!("channel-qr-step-{number}"))
        .w_full()
        .gap(10.0)
        .center_y()
        .child(
            el().size(18.0, 18.0)
                .radius(9.0)
                .fill(color(if done { GREEN } else { BASE }))
                .border_sides([1.0; 4], color(if done || current { GOLD } else { RULE }))
                .center()
                .child(label(
                    if done { "\u{2713}" } else { number },
                    10.0,
                    700.0,
                    if done { BASE } else { ink },
                )),
        )
        .child(step)
}

mod knowledge;
use knowledge::knowledge_page;

#[cfg(test)]
mod memory_pane_tests;

#[cfg(test)]
mod memory_detail_tests {
    use super::{
        memory_count, memory_kind_hint, memory_kind_label, memory_number, memory_profile_value,
        memory_when, score_band, score_share,
    };
    use serde_json::json;

    #[test]
    fn a_score_reads_as_a_share_and_a_band() {
        assert_eq!(score_share(0.85), 0.85);
        assert_eq!(score_share(85.0), 0.85);
        assert_eq!(score_band(0.8).0, "High");
        assert_eq!(score_band(0.5).0, "Medium");
        assert_eq!(score_band(0.42).0, "Low");
    }

    #[test]
    fn a_kind_says_what_it_holds_and_a_missing_count_is_a_dash() {
        assert_eq!(
            memory_kind_hint("profile"),
            "What the engine gathers about you"
        );
        assert_eq!(
            memory_kind_hint("episode"),
            "What happened in your sessions"
        );
        assert_eq!(memory_kind_label("episode"), "Episodes");
        assert_eq!(memory_kind_label("profile"), "Profile");
        assert_eq!(memory_kind_label("agent_case"), "Cases");
        assert_eq!(memory_kind_label("agent_skill"), "Skills");
        assert_eq!(memory_count(true, 18), "18");
        assert_eq!(memory_count(true, 2329), "2,329");
        assert_eq!(memory_number(1_000_000), "1,000,000");
        assert_eq!(memory_count(false, 0), "\u{2014}");
    }

    #[test]
    fn a_memory_timestamp_reads_as_month_day_and_clock() {
        assert_eq!(memory_when("2026-12-27 09:30"), "Dec 27 09:30");
        assert_eq!(memory_when("2026-01-05T08:07:11Z"), "Jan 5 08:07");
        assert_eq!(memory_when("not a date"), "not a date");
    }

    #[test]
    fn a_profile_value_reads_as_prose() {
        assert_eq!(memory_profile_value(&json!(null)), "");
        assert_eq!(memory_profile_value(&json!("calm")), "calm");
        assert_eq!(memory_profile_value(&json!(["a", "b"])), "a\nb");
        assert_eq!(memory_profile_value(&json!({"name": "Ada"})), "name: Ada");
    }
}

#[cfg(test)]
mod task_words_tests {
    use super::{task_words, tasks_for, tasks_since};
    use crate::protocol::TaskBoardCard;

    fn card(
        category: &str,
        created_at: i64,
        updated_at: i64,
        running_since_ms: Option<i64>,
    ) -> TaskBoardCard {
        TaskBoardCard {
            session_key: "s".into(),
            session_title: "S".into(),
            group_id: "g".into(),
            title: "T".into(),
            summary: String::new(),
            status: String::new(),
            category: category.into(),
            created_at,
            updated_at,
            running_since_ms,
            events: 0,
            sub_agents: 0,
        }
    }

    #[test]
    fn an_age_climbs_from_minutes_to_hours_to_days() {
        crate::i18n::set_language("en");
        let now = 10_000_000_000;
        assert_eq!(tasks_since(0, now), "");
        assert_eq!(tasks_since(now - 30_000, now), "just now");
        assert_eq!(tasks_since(now - 120_000, now), "2m ago");
        assert_eq!(tasks_since(now - 3 * 3_600_000, now), "3h ago");
        assert_eq!(tasks_since(now - 2 * 86_400_000, now), "2d ago");
        assert_eq!(tasks_for(0, now), "");
        assert_eq!(tasks_for(now - 30_000, now), "<1m");
        assert_eq!(tasks_for(now - 120_000, now), "2m");
        assert_eq!(tasks_for(now - 3 * 3_600_000, now), "3h");
        assert_eq!(tasks_for(now - 2 * 86_400_000, now), "2d");
    }

    #[test]
    fn the_steps_of_a_task_flow_top_to_bottom_in_the_react_grid() {
        let node = |id: &str, deps: &[&str]| crate::protocol::TaskNode {
            node_id: id.into(),
            agent: "worker".into(),
            status: "completed".into(),
            depends_on: deps.iter().map(|dep| (*dep).to_owned()).collect(),
            ..Default::default()
        };
        let task = crate::protocol::TaskRow {
            id: "run-1".into(),
            kind: "dag".into(),
            status: "completed".into(),
            nodes: vec![node("a", &[]), node("b", &[]), node("c", &["a", "b"])],
            ..Default::default()
        };
        let super::task_layout::Layout {
            positions,
            size: [width, height],
            ..
        } = super::task_layout::layout(&task.nodes);
        let at = |name: &str| {
            positions
                .iter()
                .find(|(node, _, _)| node == name)
                .map(|(_, x, y)| (*x, *y))
                .unwrap()
        };
        let (ax, ay) = at("a");
        let (bx, by) = at("b");
        let (cx, cy) = at("c");
        assert_eq!(ay, 12.0);
        assert_eq!(by, 12.0);
        assert_eq!(ax, 12.0);
        assert_eq!(bx, 12.0 + 196.0 + 14.0);
        assert_eq!(cx, 12.0 + (196.0 + 14.0) / 2.0);
        assert_eq!(cy, 12.0 + 78.0 + 44.0);
        assert_eq!(width, 12.0 * 2.0 + 2.0 * 196.0 + 14.0);
        assert_eq!(height, 12.0 * 2.0 + 2.0 * 78.0 + 44.0);
    }

    #[test]
    fn a_row_line_counts_steps_and_files_the_react_way() {
        crate::i18n::set_language("en");
        let mut row = crate::protocol::TaskRow {
            id: "run-1".into(),
            kind: "dag".into(),
            status: "completed".into(),
            started_at: Some(1_000),
            ended_at: Some(61_000),
            nodes: vec![
                crate::protocol::TaskNode {
                    status: "completed".into(),
                    files: vec![crate::protocol::TaskFile {
                        path: "out.md".into(),
                        op: "write".into(),
                        ..Default::default()
                    }],
                    ..Default::default()
                },
                crate::protocol::TaskNode {
                    status: "not_executed".into(),
                    ..Default::default()
                },
            ],
            ..Default::default()
        };
        assert_eq!(super::task_step_line(&row), "1 done \u{b7} 1 not executed");
        assert_eq!(super::task_product_text(&row), "1 file changed");
        row.status = "running".into();
        row.ended_at = None;
        row.nodes[1].status = "pending".into();
        assert_eq!(super::task_step_line(&row), "Step 2/2");
        let line = super::task_row_line(&row);
        assert!(line.contains("Step 2/2"));
        assert!(line.contains("1 file changed"));
    }

    #[test]
    fn a_card_says_its_state_and_how_long_it_held() {
        crate::i18n::set_language("en");
        let now = 100_000_000;
        assert_eq!(
            task_words(&card("needs_you", 0, now - 120_000, None), now).0,
            "Needs you \u{b7} 2m"
        );
        assert_eq!(
            task_words(&card("running", 0, now - 65_000, Some(now - 65_000)), now).0,
            "Running \u{b7} 1m 5s"
        );
        assert_eq!(
            task_words(&card("completed", now - 300_000, now - 60_000, None), now).0,
            "Completed \u{b7} took 4m 0s"
        );
        assert_eq!(
            task_words(&card("idle", 0, now - 3 * 3_600_000, None), now).0,
            "Idle \u{b7} 3h"
        );
    }
}

#[cfg(test)]
mod task_board_view_tests;

#[cfg(test)]
mod phone_tests;

#[cfg(test)]
mod interaction_tests;

#[cfg(test)]
mod visual_tests {
    use super::{tool_call_icon, tool_icon};

    #[test]
    fn tool_rows_draw_the_web_clients_marks() {
        assert_eq!(tool_icon("web_search").name, "globe02");
        assert_eq!(tool_icon("web_fetch").name, "globe02");
        assert_eq!(tool_icon("image_generate").name, "image02");
        assert_eq!(tool_icon("text_to_speech").name, "volumehigh");
        assert_eq!(tool_icon("video_generate").name, "video01");
        assert_eq!(tool_icon("understand_media").name, "brain");
        assert_eq!(tool_icon("other").name, "wrench01");
    }

    #[test]
    fn a_call_row_wears_its_tools_mark_or_the_error_mark() {
        assert_eq!(tool_call_icon("web_search", true).name, "aisearch02");
        assert_eq!(tool_call_icon("exec", true).name, "documentcode");
        assert_eq!(tool_call_icon("write_file", true).name, "penciledit01");
        assert_eq!(tool_call_icon("web_fetch", true).name, "internet");
        assert_eq!(tool_call_icon("read_file", true).name, "bookopen02");
        assert_eq!(tool_call_icon("exec", false).name, "alertcircle");
    }
}

#[cfg(test)]
mod thinking_label_tests {
    use super::thinking_label;
    use crate::app::{Entry, Role};

    fn thought(live: bool, started: f64, ms: Option<u64>) -> Entry {
        Entry {
            id: 1,
            role: Role::Thinking,
            text: "plan".into(),
            tool: None,
            delivery: None,
            artifact: None,
            runtime: None,
            notice: None,
            fold: None,
            when: None,
            think_live: live,
            think_started: started,
            think_ms: ms,
            mid_turn: false,
        }
    }

    #[test]
    fn a_live_thought_clocks_its_seconds() {
        crate::i18n::set_language("en");
        let live = thought(true, 10.0, None);
        assert_eq!(thinking_label(&live, 10.4), "Thinking\u{2026}");
        assert_eq!(thinking_label(&live, 15.0), "Thinking\u{2026} (5s)");
    }

    #[test]
    fn a_finished_thought_says_its_span() {
        crate::i18n::set_language("en");
        assert_eq!(thinking_label(&thought(false, 0.0, None), 0.0), "Thought");
        assert_eq!(
            thinking_label(&thought(false, 0.0, Some(500)), 0.0),
            "Thought"
        );
        assert_eq!(
            thinking_label(&thought(false, 0.0, Some(5000)), 0.0),
            "Thought for 5s"
        );
        for key in [
            "gui.think.live",
            "gui.think.label",
            "gui.transcript.think_done",
        ] {
            let values = crate::i18n::shared_values(key);
            assert_eq!(values.len(), 2, "{key} needs both languages");
            if key == "gui.transcript.think_done" {
                assert_eq!(values[0], "{label} for {t}");
                assert!(values[1].contains("{label}") && values[1].contains("{t}"));
            } else {
                assert!(
                    values[1].chars().any(|ch| ch as u32 >= 0x4e00),
                    "{key} has no Chinese: {}",
                    values[1]
                );
            }
        }
    }
}

#[cfg(test)]
mod approval_words_tests {
    use super::approval_words;
    use crate::protocol::{Approval, ApprovalOrigin};
    use serde_json::json;

    fn request(kind: &str, family: &str, evidence: serde_json::Value) -> Approval {
        Approval {
            approval_id: "ap".into(),
            conversation_id: None,
            command: String::new(),
            description: String::new(),
            kind: kind.into(),
            family: family.into(),
            suggested_pattern: String::new(),
            origin: None,
            evidence,
        }
    }

    #[test]
    fn a_shell_command_is_asked_about_in_its_own_words() {
        crate::i18n::set_language("en");
        let pending = request("shell.exec", "shell", json!({"cwd": "/work/raven"}));
        let (title, why) = approval_words(&pending);
        assert_eq!(title, "Allow Raven to run this command?");
        assert_eq!(
            why,
            "Raven wants to run a command in /work/raven; you have not allowed it yet."
        );
    }

    #[test]
    fn a_delete_command_names_the_family_it_carries() {
        crate::i18n::set_language("en");
        let pending = request("shell.exec", "delete_command", json!({"cwd": "/work"}));
        let (title, _why) = approval_words(&pending);
        assert_eq!(title, "Allow Raven to delete files?");
    }

    #[test]
    fn a_file_write_names_the_file() {
        crate::i18n::set_language("en");
        let pending = request("file.write", "", json!({"path": "/work/notes.md"}));
        let (title, why) = approval_words(&pending);
        assert_eq!(title, "Allow Raven to edit notes.md?");
        assert!(why.contains("/work/notes.md"));
    }

    #[test]
    fn an_mcp_call_names_the_tool_and_the_server() {
        crate::i18n::set_language("en");
        let pending = request("mcp.call", "", json!({"server": "docs", "tool": "search"}));
        let (title, why) = approval_words(&pending);
        assert_eq!(title, "Allow Raven to use search?");
        assert!(why.contains("external tool docs"));
    }

    #[test]
    fn several_blocked_addresses_are_counted() {
        crate::i18n::set_language("en");
        let pending = request(
            "sandbox.network",
            "",
            json!({"targets": [
                {"host": "a.test", "port": 443},
                {"host": "b.test", "port": 80}
            ]}),
        );
        let (title, why) = approval_words(&pending);
        assert_eq!(title, "Allow Raven to connect to these 2 addresses?");
        assert!(why.contains("blocked these connections"));
    }

    #[test]
    fn a_subagent_asks_in_its_own_name() {
        crate::i18n::set_language("en");
        let mut pending = request("unknown", "", json!({}));
        pending.origin = Some(ApprovalOrigin {
            kind: "subagent".into(),
            name: "Scout".into(),
        });
        let (title, _) = approval_words(&pending);
        assert_eq!(title, "Allow Scout to do this?");
    }
}
