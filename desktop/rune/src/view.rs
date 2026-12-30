//! Native conversation window, session rail and composer.

mod phone;
pub mod theme;
mod waterfall;

use std::borrow::Cow;
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};

use rune::{
    Color, Cx, El, GrowthSpec, HasPopup, Icon, LoopSpec, Pixels, ScrollSpec, SurfaceFit, TextEdit,
    TextStyle, Transition, col, el, row, text, text_input,
};
use rune_kit::{CodeFrame, Kit, Markdown, ScrollBar};
use serde_json::{Map, Value};

use crate::app::ClarifyForm;
use crate::app::knowledge::{BaseMark, BaseTab, PAGE_SIZE};
use crate::app::trajectory;
use crate::app::{
    ASK_CLIP_LINES, Action, AgentFilter, AgentGridEntry, ChannelEdit, ChannelQrPhase, ChannelShown,
    ChannelTab, Connection, CronEdit, DATE_GAP_MINUTES, DeskChange, DeskPane, DeskPaneKind, Entry,
    ExtAgentsTab, ImportRowKind, KnowledgeAddKind, Lightbox, MoveOn, PERMISSION_TIERS, Role,
    RoleValue, SavedRule, SearchMatch, SettingsTab, SkillFilter, SkillsTab, State, SubagentOrb,
    SubagentsTab, TRAJECTORY_CHILD_CHUNK, TRAJECTORY_JSON_OPEN_DEPTH, TaskBoardView, TasksView,
    Theme, TrajectoryView, UpgradeCard, agent_last_test_title, agent_test_press_label,
    ask_is_clipped, channel_console_url, channel_edit_groups, channel_foot, channel_line,
    channel_scan_login, channel_shown, chat_context_pin, chat_effort, chat_iter_cap, is_image_path,
    looks_binary, remedy_command, remedy_lead, remedy_why, role_clearable, role_everos_missing,
    role_everos_section, role_follows_chat, role_kind, role_locked, role_media_kind, role_name,
    role_offered_models, role_optional, role_provider_name, role_providers, role_use, role_value,
    role_visible, split_attachments, tool_blocker, tool_role_of, web_borrowed_key, web_key_on_file,
    web_vendor, web_vendor_choices, web_vendor_label, web_vendor_serves_pictures, web_vendor_url,
};
use crate::clock::{self, Moment};
use crate::cron::Freq;
use crate::icons;
use crate::protocol::{
    AgentPluginRow, AgentPluginServer, Approval, BrowserRef, BrowserTab, BugReportItem, ChannelRow,
    ClarifyQuestion, ConfirmRequest, CredentialRequest, CronJob, CtxParts, DagRunRow,
    DagRunSnapshot, DagSnapshotNode, Decision, Deliverable, DirectTurn, ExtAgentRow, ExtSkill,
    ExtTool, Grant, InstanceRow, KnowledgeBase, KnowledgeChunk, KnowledgeDocument, KnowledgeHit,
    MachineRow, McpServer, MemoryItem, MemoryStats, ModelCandidate, PresetChoice, ProviderModels,
    Remedy, SearchHit, Session, SessionOrigin, SubagentCall, SubagentMessage, TaskBoardCard,
    TaskNode, TaskRow, TrajectoryBlockDescriptor, TrajectoryEntry, TrajectoryTurn, UsageModel,
    UsageTotals,
};

use phone::*;
use theme::*;
use theme::{
    AMBER as GOLD, HOVER as WASH, INK as BASE, LINE as RULE, MARK_PLATE as PLATE, MOSS as GREEN,
    SIDE_BG as RAIL, SURFACE as PANEL,
};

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
            self.width
        } else {
            (self.main_width(state) - 300.0).clamp(320.0, 421.0)
        }
    }

    fn chat_width(self, state: &State) -> f32 {
        let width = self.main_width(state);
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
        || state.import_export_open
        || state.onboard_open
        || state.trajectory_open
        || state.extagents_open
        || state.knowledge_open
        || state.memory_open
        || state.dag_open
        || state.tasks_open
        || state.skill_detail_open
        || state.tool_detail_open
        || state.plugin_detail_open
        || state.mcp_detail_open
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

fn label(value: impl Into<String>, size: f32, weight: f32, ink: Tone) -> El {
    let value = crate::i18n::localize(value.into());
    text(value.clone())
        .font(TextStyle::new(size, weight).lh(size + 6.0))
        .color(color(ink))
        .help_when_truncated(value)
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
        .center_y()
        .justify_between()
        .gap(12.0)
        .child(
            label(title, FS_PAGE, 600.0, TEXT)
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

fn provider_monogram(name: &str, slug: &str) -> String {
    name.chars()
        .find(|ch| ch.is_alphanumeric())
        .or_else(|| slug.chars().find(|ch| ch.is_alphanumeric()))
        .map(|ch| ch.to_uppercase().collect())
        .unwrap_or_else(|| "?".into())
}

fn provider_mark(name: &str, slug: &str, size: f32) -> El {
    col()
        .size(size, size)
        .center()
        .radius(size * 0.26)
        .fill(color(WASH))
        .border_sides([1.0; 4], color(RULE))
        .child(label(
            provider_monogram(name, slug),
            size * 0.45,
            650.0,
            GOLD,
        ))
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

/// A menu item: a compact button, so a row of them fits inside the rail.
fn menu_button(key: &str, title: &str, action: impl Fn(&mut State, &mut rune::Tx) + 'static) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let title = title.as_str();
    row()
        .key(key)
        .role("button")
        .label(title)
        .focusable(true)
        .h(20.0)
        .px(4.5)
        .center()
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(label(title, 10.5, 600.0, MUTED))
        .on_press(action)
}

fn glyph(icon: &'static Icon, size: f32, ink: Tone) -> El {
    rune::icon(icon, size).color(color(ink))
}

fn spinner(size: f32, ink: Tone) -> El {
    rune::icon(&icons::LOADING, size)
        .color(color(ink))
        .looping(LoopSpec::rotation(1.1))
}

fn appear() -> Transition {
    Transition::offset(0.0, -4.0).combined(Transition::opacity())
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
            .border_sides([3.0, 0.0, 0.0, 0.0], color(GOLD));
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
    let deleting = state.rail_delete.as_deref() == Some(id.as_str());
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
        .label(entry.label())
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
            .border_sides([3.0, 0.0, 0.0, 0.0], color(GOLD));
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
            "run" => el()
                .size(6.0, 6.0)
                .radius(3.0)
                .fill(color(GOLD))
                .looping(LoopSpec::opacity(1.6, 0.0, 0.35, 1.0)),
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
                .border_sides([2.0; 4], color(SKY).alpha(0.30))
                .looping(LoopSpec::opacity(1.6, 0.0, 0.35, 1.0)),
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
            .size(24.0, 24.0)
            .center()
            .radius(6.0)
            .hover_fill(color(WASH))
            .group_opacity(0.0, 1.0)
            .help(more)
            .child(glyph(&icons::MORE, 13.0, MUTED))
            .on_press(move |s: &mut State| s.toggle_row_menu(&menu_id)),
    );
    let mut block = col()
        .key(format!("session-block-{id}"))
        .w_full()
        .gap(4.0)
        .child(item);
    if menu_open {
        block = block.child(session_row_menu(entry));
    }
    if deleting {
        block = block.child(session_row_delete(entry));
    }
    block
}

/// A row's own menu: what the reader can do to that conversation.
fn session_row_menu(entry: &Session) -> El {
    let id = entry.id.clone();
    let pinned = entry.pinned;
    let imported = entry.origin() == SessionOrigin::Imported;
    let rename_id = id.clone();
    let pin_id = id.clone();
    let archive_id = id.clone();
    let delete_id = id.clone();
    let mut menu = row()
        .key(format!("session-menu-panel-{id}"))
        .w_full()
        .gap(5.0)
        .padding(6.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear())
        .child(menu_button(
            &format!("session-menu-rename-{id}"),
            "Rename",
            move |s: &mut State, tx: &mut rune::Tx| {
                s.begin_row_rename(&rename_id);
                tx.focus(format!("session-rename-{rename_id}"), true);
            },
        ));
    if !imported {
        menu = menu
            .child(menu_button(
                &format!("session-menu-pin-{id}"),
                if pinned { "Unpin" } else { "Pin" },
                move |s: &mut State, _tx: &mut rune::Tx| s.toggle_session_pin(&pin_id),
            ))
            .child(menu_button(
                &format!("session-menu-archive-{id}"),
                "Archive",
                move |s: &mut State, _tx: &mut rune::Tx| s.archive_session(&archive_id),
            ));
    }
    menu.child(menu_button(
        &format!("session-menu-delete-{id}"),
        "Delete",
        move |s: &mut State, _tx: &mut rune::Tx| s.ask_row_delete(&delete_id),
    ))
}

/// The line that asks before a row's conversation is deleted.
fn session_row_delete(entry: &Session) -> El {
    let id = entry.id.clone();
    let ask = crate::i18n::localize("Delete this session?".to_owned());
    row()
        .key(format!("session-delete-{id}"))
        .w_full()
        .gap(6.0)
        .padding(7.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear())
        .child(label(&ask, 11.5, 600.0, ERROR).grow(1.0))
        .child(caption_button(
            &format!("session-delete-cancel-{id}"),
            "Cancel",
            true,
            move |s: &mut State| s.cancel_row_delete(),
        ))
        .child(caption_button(
            &format!("session-delete-confirm-{id}"),
            "Delete",
            true,
            move |s: &mut State| s.confirm_row_delete(),
        ))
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
            .child(label(title, 12.0, 400.0, MUTED).grow(1.0));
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
        .child(label(title, 12.0, 400.0, MUTED))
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

/// One message a term found: who said it and what they said. The
/// conversation it belongs to is the heading above it.
fn hit_row(hit: &SearchHit, selected: bool) -> El {
    let snippet: String = hit.text.chars().take(160).collect();
    let who = match hit.role.as_deref() {
        Some("user") => shared_word("gui.find.role_user", "You"),
        Some("assistant") => shared_word("gui.find.role_assistant", "Raven"),
        _ => String::new(),
    };
    let found = hit.clone();
    let name = if who.is_empty() {
        snippet.clone()
    } else {
        format!("{}: {snippet}", who)
    };
    let mut words = row().w_full().gap(8.0).center_y();
    if !who.is_empty() {
        words = words.child(label(who.as_str(), 11.0, 500.0, FAINT));
    }
    words = words.child(
        label(snippet.as_str(), 12.0, 450.0, MUTED)
            .grow(1.0)
            .min_w(0.0)
            .wrap_anywhere(),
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
fn search_session_row(entry: &Session, messages: usize, selected: bool) -> El {
    let title = entry.label();
    let mut head = row().w_full().gap(8.0).center_y();
    head = head.child(
        label(title, 13.5, if selected { 500.0 } else { 450.0 }, TEXT)
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
    );
    if messages > 0 {
        let count = messages.to_string();
        let text = shared_fill("gui.find.hits", "{n} messages", &[("n", &count)]);
        head = head.child(label(text.as_str(), 11.0, 500.0, FAINT));
    }
    let mut block = col()
        .key(format!("search-session-{}", entry.id))
        .role("option")
        .label(title)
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
        .child(head);
    if !entry.preview.trim().is_empty() {
        block = block.child(label(entry.preview.as_str(), 12.0, 450.0, MUTED).truncate());
    }
    let opened = entry.clone();
    block.on_press(move |s: &mut State| {
        s.choose_search_session(&opened);
    })
}

/// What the search says when it found nothing: the emptiness of the term,
/// or the hint that the search has not run yet.
fn search_empty_text(state: &State) -> String {
    if state.search_term_is_current() {
        shared_word("gui.find.empty", "No conversation matches that.")
    } else {
        "Return to search".to_owned()
    }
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
            index == at,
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
            items.push(hit_row(hit, index == at));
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
        .controls("find-list")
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
    if showing && !active_key.is_empty() {
        field = field.active_descendant(active_key);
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
    el().key("find-veil")
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .fill(color(SCRIM_DETAIL))
        .backdrop_blur(3.0)
        .center()
        .child(card)
}

/// The rail's import row: one line saying what the import is doing, the
/// count on the right, a thin bar under it. The line is a status, not a
/// report: which agent, how many items, which one failed is said elsewhere.
fn import_row(state: &State) -> Option<El> {
    let entry = state.import_row()?;
    let running = matches!(entry.kind, ImportRowKind::Run | ImportRowKind::Wrap);
    let name = match entry.kind {
        ImportRowKind::Scan => crate::i18n::tr("Looking for data to sync"),
        ImportRowKind::Run => crate::i18n::tr("Syncing data"),
        ImportRowKind::Paused => crate::i18n::tr("Sync paused"),
        ImportRowKind::Done => crate::i18n::tr("Memory import finished"),
        ImportRowKind::Wrap => match entry.phase.as_ref().map(|phase| phase.kind.as_str()) {
            Some("profile") => crate::i18n::tr("Building your profile"),
            Some("skills") => crate::i18n::tr("Installing skills"),
            _ => crate::i18n::tr("Syncing data"),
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
                crate::i18n::fill("{n} did not make it", &[("n", &failed)])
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
        ImportRowKind::Paused => crate::i18n::tr("Resume import"),
        _ => crate::i18n::tr("Retry what failed"),
    };
    let ink = if entry.failed > 0 { ERROR } else { TEXT };
    // A row that can be acted on is named by the action, the way a button is;
    // a row that cannot is named by what it says.
    let spoken = if entry.clickable {
        action.clone()
    } else if count.is_empty() {
        name.clone()
    } else {
        format!("{} {}", name, count)
    };
    let mut main = row()
        .key("import-row-main")
        .role("button")
        .label(spoken.as_str())
        .focusable(entry.clickable)
        .disabled(!entry.clickable)
        .grow(1.0)
        .gap(7.0)
        .h(20.0)
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(el().size(6.0, 6.0).radius(3.0).fill(color(GOLD)))
        .child(label(name.as_str(), 11.5, 600.0, ink));
    if !count.is_empty() {
        main = main.child(mono_label(count.as_str(), 11.0, 500.0, MUTED));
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
            "Stop sync",
            State::stop_import,
        ));
    } else if entry.kind == ImportRowKind::Done {
        line = line.child(import_row_close(
            "import-row-dismiss",
            "Dismiss",
            State::dismiss_import,
        ));
    }
    let frac = (entry.pct as f32 / 100.0).clamp(0.0, 1.0);
    Some(
        col()
            .key("import-row")
            .role("status")
            .w_full()
            .gap(5.0)
            .child(line)
            .child(
                col()
                    .w_full()
                    .h(3.0)
                    .radius(2.0)
                    .fill(color(RULE))
                    .child(el().w_frac(frac).h_full().fill(color(GOLD))),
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
/// any more, but which folder it is stays worth knowing. A conversation
/// without one says so, rather than leaving the reader to guess whether the
/// tag failed to draw.
fn workdir_tag(state: &State) -> Option<El> {
    let dir = if let Some(session) = state.selected.as_ref() {
        session.workdir.as_deref().unwrap_or("").trim()
    } else if let Some(draft) = state.draft.as_ref() {
        draft.workdir.as_deref().unwrap_or("").trim()
    } else {
        return None;
    };
    let (name, title) = if dir.is_empty() {
        (
            crate::i18n::tr("Default folder"),
            crate::i18n::tr("Work in the default folder"),
        )
    } else {
        (workdir_base(dir).to_owned(), dir.to_owned())
    };
    let spoken = crate::i18n::fill("Workspace: {label}", &[("label", &name)]);
    Some(
        row()
            .key("workdir-tag")
            .label(spoken.as_str())
            .gap(5.0)
            .center_y()
            .max_w(180.0)
            .shrink()
            .child(glyph(&icons::FOLDER, 12.0, FAINT))
            .child(
                mono_label(name.as_str(), 11.0, 400.0, FAINT)
                    .shrink()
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
        .child(label("Folder", 10.5, 600.0, MUTED));
    let default = crate::i18n::localize("Default folder".into());
    let default = default.as_str();
    let default_help = crate::i18n::localize("Work in the default folder".into());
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
        menu = menu.child(
            row()
                .key("new-session-pick")
                .role("button")
                .label("Choose a local folder...")
                .focusable(true)
                .w_full()
                .gap(6.0)
                .h(20.0)
                .px(4.5)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::FOLDER, 11.0, MUTED))
                .child(label("Choose a local folder...", 10.5, 600.0, MUTED))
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
            }
        })
}

/// The notice in the rail's foot: a newer Raven is out, and the row says so
/// and offers the upgrade, the way the web client's foot does.
fn update_note(state: &State) -> Option<El> {
    let latest = state.latest_version.as_ref()?;
    let text = crate::i18n::fill("v{version} is available", &[("version", latest)]);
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
            .child(label(
                crate::i18n::localize("Upgrade".into()),
                12.5,
                600.0,
                GOLD,
            ))
            .on_press(State::ask_upgrade_from_rail),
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
        .child(rail_row(
            "import-session",
            &icons::FILE_IMPORT,
            &shared_word("gui.nav.import", "Import session"),
            false,
            None,
            |s| {
                s.close_rail_more();
                s.close_navigation();
                s.show_import_export();
            },
        ))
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
            state.skills_open
                || state.skill_detail_open
                || state.tool_detail_open
                || state.plugin_detail_open
                || state.mcp_detail_open,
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
    let mut more = row()
        .key("rail-more")
        .role("button")
        .label(more_title.as_str())
        .expanded(state.rail_more_open)
        .has_popup(rune::HasPopup::Menu)
        .controls("rail-more-panel")
        .focusable(true)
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
            .border_sides([3.0, 0.0, 0.0, 0.0], color(GOLD));
    }
    nav = nav.child(more);
    if state.rail_more_open {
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
        foot = foot.child(import);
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
    let now = crate::clock::now();
    rune::memo(
        format!(
            "entry-{}-{}",
            entry.id,
            session.as_deref().unwrap_or_default()
        ),
        (
            (entry.text.len(), light_mode()),
            live,
            copied,
            session.as_deref(),
            open,
            clip,
            expanded,
            folded,
            tool_open,
            pictures,
            (now.year, now.month, now.day),
            previous.map(|when| (when.year, when.month, when.day, when.hour, when.minute)),
        ),
        || {
            if entry.role == Role::User {
                let mut column = col().w_full().items_end().gap(7.0);
                if let Some(line) = date_line(entry.when, previous.as_ref(), &now) {
                    column = column.child(
                        col()
                            .key(format!("date-{}", entry.id))
                            .w_full()
                            .items_center()
                            .child(mono_label(&line, 11.0, 450.0, MUTED)),
                    );
                }
                match entry.runtime.as_ref() {
                    Some(turn) => column = column.child(runtime_chip(turn)),
                    None => column = column.child(label("You", 12.0, 600.0, MUTED)),
                }
                // A picture is a thing to look at, so it stands above the
                // question rather than inside it.
                if let Some(photos) = ask_photos(state, entry) {
                    column = column.child(photos);
                }
                if !entry.text.trim().is_empty() {
                    let body = split_attachments(&entry.text).0;
                    let clipped = ask_is_clipped(body.trim());
                    let bubble = col()
                        .key(format!("bubble-{}", entry.id))
                        .max_w_frac(BUBBLE_MAX)
                        .px(12.0)
                        .py((40.0 - BODY_LINE) / 2.0)
                        .radius(CARD_R)
                        .fill(color(BUBBLE_ME))
                        .child(user_content(entry, clipped && !clip, expanded));
                    column = column.child(bubble);
                    if clipped {
                        column = column.child(ask_clip_button(entry.id, clip));
                    }
                    column = column.child(ask_foot(entry, copied, &now));
                }
                column
            } else if entry.role == Role::Thinking {
                thinking_entry_card(entry)
            } else if entry.role == Role::Tool {
                tool_entry_card(state, entry, copied)
            } else if entry.role == Role::Deliverable {
                deliverable_entry_card(entry)
            } else if entry.role == Role::Delivered {
                delivered_entry_card(entry, open)
            } else if entry.role == Role::Notice {
                notice_entry_card(entry)
            } else if entry.role == Role::Fold {
                fold_entry_card(state, entry)
            } else {
                let kit = raven_kit(light_mode());
                let answer_id = entry.id;
                let paths = crate::app::PathIndex::of(state);
                let code_surface = answer_id.to_string();
                let code_copied = state.code_copied_block(&code_surface);
                let host_local = state.host_is_local;
                col()
                    .w_full()
                    .gap(12.0)
                    .padding(16.0)
                    .radius(CARD_R)
                    .fill(color(CARD_GLASS))
                    .box_shadow(glass_edge())
                    .box_shadow(glass_rim())
                    .box_shadow(glass_shadow())
                    .child(label("Raven", 13.0, 650.0, GOLD))
                    .child(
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
                    )
                    .child(reply_foot(
                        entry,
                        copied,
                        session.clone(),
                        !state.reads_imported(),
                        &now,
                    ))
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
        .child(label("Done", 12.0, 550.0, MUTED))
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
    let mut acts = row()
        .gap(8.0)
        .child(copy_button(id, "reply-copy", entry.text.clone(), copied));
    if session.is_some() && branchable {
        acts = acts.child(
            row()
                .key(format!("reply-branch-{id}"))
                .role("button")
                .label(crate::i18n::localize("Branch".into()))
                .focusable(true)
                .h(22.0)
                .px(7.0)
                .gap(5.0)
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::BRANCH, 12.0, MUTED))
                .child(label("Branch", 11.0, 550.0, MUTED))
                .on_press(|s: &mut State, _tx: &mut rune::Tx| {
                    s.branch_session();
                }),
        );
    }
    if let Some(when) = entry.when {
        acts = acts.child(mono_label(
            crate::clock::stamp(&when, now).as_str(),
            10.5,
            450.0,
            MUTED,
        ));
    }
    acts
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
        Some(format!("{} {clock}", crate::i18n::tr("Today")))
    } else if days == 1 {
        Some(format!("{} {clock}", crate::i18n::tr("Yesterday")))
    } else {
        Some(crate::clock::stamp(&when, now))
    }
}

/// The line under a question: when it was asked, and the button that copies
/// it, the way the React transcript carries them under the reader's own
/// words.
fn ask_foot(entry: &Entry, copied: bool, now: &crate::clock::Moment) -> El {
    let body = split_attachments(&entry.text).0;
    let mut foot = row().gap(8.0);
    if let Some(when) = entry.when {
        foot = foot.child(mono_label(
            crate::clock::stamp(&when, now).as_str(),
            10.5,
            450.0,
            MUTED,
        ));
    }
    foot.child(copy_button(entry.id, "ask-copy", body, copied))
}

/// The button that copies a row's words.
fn copy_button(id: u64, prefix: &str, text: String, copied: bool) -> El {
    let title = if copied { "Copied" } else { "Copy" };
    let ink = if copied { GREEN } else { MUTED };
    row()
        .key(format!("{prefix}-{id}"))
        .role("button")
        .label(crate::i18n::localize(title.into()))
        .focusable(true)
        .h(22.0)
        .px(7.0)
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
        })
}

/// Gives every fenced block its own Copy button and names its language,
/// the way the web client's code cards carry both. `surface` names the
/// prose on screen, so only the block copied on it shows the tick.
fn code_copy_frame(
    surface: String,
    copied: Option<usize>,
) -> impl Fn(El, &CodeFrame<'_>) -> El + 'static {
    move |card, frame| {
        let index = frame.index;
        let source = frame.source.to_owned();
        let is_copied = copied == Some(index);
        let title = if is_copied { "Copied" } else { "Copy" };
        let ink = if is_copied { GREEN } else { MUTED };
        let mut head = row()
            .key(format!("code-head-{index}"))
            .w_full()
            .center_y()
            .gap(8.0);
        if let Some(language) = frame.language {
            head = head.child(
                text(format!("< {} >", language.to_uppercase()))
                    .font(TextStyle::new(11.5, 500.0).mono().lh(18.0))
                    .color(color(MUTED)),
            );
        }
        let press_surface = surface.clone();
        head = head.child(el().grow(1.0)).child(
            row()
                .key(format!("code-copy-{surface}-{index}"))
                .role("button")
                .label(crate::i18n::localize(title.into()))
                .focusable(true)
                .h(22.0)
                .px(7.0)
                .gap(5.0)
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(glyph(
                    if is_copied {
                        &icons::TICK
                    } else {
                        &icons::COPY
                    },
                    12.0,
                    ink,
                ))
                .child(label(title, 11.0, 550.0, ink))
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
                                    std::time::Duration::from_millis(2100),
                                );
                            }
                        },
                    );
                }),
        );
        col()
            .key(format!("code-block-{index}"))
            .w_full()
            .gap(4.0)
            .child(head)
            .child(card)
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
    if state.entries.is_empty() {
        let (title, detail) = if state.selected.is_some() {
            (
                "Start the conversation",
                "Send a message to Raven to begin this session.",
            )
        } else {
            (
                "Your conversations",
                "Open a session from the sidebar or start a new one.",
            )
        };
        viewport = viewport.child(
            col()
                .w_full()
                .grow(1.0)
                .center()
                .px(18.0)
                .gap(8.0)
                .child(label(title, 23.0, 600.0, TEXT))
                .child(label(detail, 14.0, 450.0, MUTED).wrap_anywhere()),
        );
    } else {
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
                    s.entry_window = range;
                    true
                }),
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
    let name = crate::i18n::localize("Back to the bottom".into());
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
fn upgrade_shade(state: &State) -> Option<El> {
    let card = state.upgrade_card.as_ref()?;
    Some(
        el().key("upgrade-shade")
            .absolute(0.0, 0.0)
            .w_full()
            .h_full()
            .fill(color(Tone::fixed(0x000000)).alpha(0.55))
            .center()
            .child(upgrade_card(state, card)),
    )
}

/// The card the upgrade stands over the window with: what it says, the bar
/// that shows the install running, and the command the reader can run by
/// hand when the upgrade was refused.
fn upgrade_card(state: &State, card: &UpgradeCard) -> El {
    let kit = raven_kit(light_mode());
    let mut body = col()
        .key("upgrade-card")
        .w(440.0)
        .padding(18.0)
        .gap(12.0)
        .radius(MODAL_R)
        .fill(color(PANEL))
        .box_shadows_slice(&kit.elevation.overlay)
        .border_sides([1.0; 4], color(RULE))
        .child(label(card.text.as_str(), 14.0, 600.0, TEXT).wrap_anywhere());
    let Some(failure) = &card.failure else {
        // Nothing has gone wrong yet: the bar says the install is running.
        return body.child(rune_kit::Progress::new(None).build(&kit));
    };
    body = body.child(label(failure.detail.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    if let Some(command) = &failure.command {
        body = body.child(
            row()
                .w_full()
                .gap(8.0)
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .padding(9.0)
                        .radius(8.0)
                        .fill(color(BASE))
                        .child(
                            text(command.as_str())
                                .font(TextStyle::new(12.0, 500.0).mono().lh(18.0))
                                .color(color(GOLD))
                                .wrap_anywhere(),
                        ),
                )
                .child(upgrade_copy_button(command.clone(), state.upgrade_copied)),
        );
    }
    body.child(row().w_full().justify_end().child(button(
        "upgrade-close",
        "Close",
        false,
        true,
        State::close_upgrade_card,
    )))
}

/// The card's copy button: the command the reader can run by hand, and the
/// word that says it was copied.
fn upgrade_copy_button(command: String, copied: bool) -> El {
    let title = if copied { "Copied" } else { "Copy" };
    let ink = if copied { GREEN } else { MUTED };
    row()
        .key("upgrade-copy")
        .role("button")
        .label(crate::i18n::localize(title.into()))
        .focusable(true)
        .h(26.0)
        .px(9.0)
        .gap(5.0)
        .radius(CTL_R)
        .hover_fill(color(WASH))
        .child(glyph(
            if copied { &icons::TICK } else { &icons::COPY },
            12.0,
            ink,
        ))
        .child(label(title, 11.5, 550.0, ink))
        .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
            let text = command.clone();
            tx.copy_then(
                text,
                move |s: &mut State, res: Result<(), rune::CopyError>, tx: &mut rune::Tx| {
                    if res.is_ok() {
                        s.upgrade_copied = true;
                        s.upgrade_copied_at = Some(s.clock_s);
                        tx.wake_after_key(
                            rune::WakeKey::new(1),
                            std::time::Duration::from_millis(2100),
                        );
                    }
                },
            );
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
        return crate::i18n::tr("just now");
    }
    if minutes < 60 {
        return crate::i18n::fill("{n}m ago", &[("n", &minutes.to_string())]);
    }
    let hours = minutes / 60;
    if hours < 24 {
        return crate::i18n::fill("{n}h ago", &[("n", &hours.to_string())]);
    }
    crate::i18n::fill("{n}d ago", &[("n", &(hours / 24).to_string())])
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
            color(GOLD)
        } else if hovered {
            color(MUTED)
        } else {
            color(MUTED).alpha(0.4)
        };
        let turn_name = crate::i18n::fill("Turn {n}", &[("n", &(turn_index + 1).to_string())]);
        let mut said = turn_nav_said(entry);
        if said.chars().count() > TURN_NAV_NAME_MAX {
            said = said.chars().take(TURN_NAV_NAME_MAX).collect::<String>() + "...";
        }
        let aria = format!("{turn_name}: {said}");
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
                .cursor(rune::Cursor::Pointer)
                .child(
                    el().key(format!("turn-nav-bar-{id}"))
                        .w(bar_w)
                        .h(2.0)
                        .radius(1.0)
                        .fill(bar_ink),
                )
                .on_hover_change(move |s: &mut State, over, _tx: &mut rune::Tx| {
                    s.set_turn_nav_hover(id, over);
                })
                .on_focus_change(move |s: &mut State, focused, _tx: &mut rune::Tx| {
                    s.set_turn_nav_hover(id, focused);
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
        Some(when) => format!("{label} \u{b7} {}", turn_nav_ago(&when, &now)),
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
    } else if action == "restart" {
        let said = if gate_word(row, "target") == "restart" {
            "Restart the whole Raven process so the pending changes take effect. Channels reconnect after a few seconds."
        } else {
            "Reload Raven so the pending changes take effect. The process stays up; running work finishes first."
        };
        parts.push(gate_note(said));
    } else if action == "add" {
        for (name, model) in gate_agents(row) {
            parts.push(label(
                crate::i18n::fill("Connect {name}", &[("name", &name)]),
                12.0,
                550.0,
                TEXT,
            ));
            if !model.is_empty() {
                parts.push(label(
                    crate::i18n::fill("Model: {model}", &[("model", &model)]),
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
        parts.push(label(
            crate::i18n::fill("Security: {note}", &[("note", &sensitive)]),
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

/// The agents a configuration change would connect, by name and model.
fn gate_agents(row: &serde_json::Value) -> Vec<(String, String)> {
    let Some(agents) = row.get("agents").and_then(serde_json::Value::as_array) else {
        return Vec::new();
    };
    agents
        .iter()
        .map(|agent| (gate_word(agent, "title"), gate_word(agent, "model")))
        .filter(|(name, _)| !name.is_empty())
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

fn approval(state: &State, pending: &Approval) -> El {
    let allow_id = pending.approval_id.clone();
    let deny_id = allow_id.clone();
    let mut detail = col()
        .w_full()
        .gap(6.0)
        .max_h(125.0)
        .scroll(ScrollSpec::default());
    if let Some(origin) = &pending.origin
        && !origin.name.is_empty()
    {
        detail = detail.child(label(&origin.name, 12.0, 550.0, MUTED).wrap_anywhere());
    }
    // What the reader is judging, laid out by the kind of the request.
    if let Some(evidence) = gate_evidence(&pending.kind, &pending.evidence, &pending.command) {
        detail = detail.child(evidence);
    }
    let mut card = col()
        .key(format!("approval-{}", pending.approval_id))
        .role("group")
        .label(crate::i18n::localize("Tool approval".into()))
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label("Approval required", 13.0, 650.0, GOLD))
        .child(
            label(
                if pending.description.is_empty() {
                    &pending.kind
                } else {
                    &pending.description
                },
                13.0,
                500.0,
                TEXT,
            )
            .wrap_anywhere(),
        )
        .child(detail);
    if let Some(Grant::Always(pattern)) = pending.grant() {
        card = card.child(
            label(
                crate::i18n::fill(
                    "Always allow saves the rule {pattern}, for every working directory",
                    &[("pattern", &pattern)],
                ),
                12.0,
                500.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    let mut buttons = row().w_full().justify_end().gap(8.0).child(button(
        "deny",
        "Deny",
        false,
        state.can_switch(),
        move |s| s.respond(&deny_id, Decision::Deny),
    ));
    match pending.grant() {
        Some(Grant::Session) => {
            let id = allow_id.clone();
            buttons = buttons.child(button(
                "allow-session",
                "Allow for this session",
                false,
                state.can_switch(),
                move |s| s.respond(&id, Decision::AllowSession),
            ));
        }
        Some(Grant::Always(_)) => {
            let id = allow_id.clone();
            buttons = buttons.child(button(
                "allow-always",
                "Always allow",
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
        "Allow once",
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
                crate::i18n::fill(
                    "Won't ask again for: {pattern}, in every working directory",
                    &[("pattern", &pattern)],
                ),
                12.5,
                500.0,
                MUTED,
            )
            .grow(1.0)
            .wrap_anywhere(),
        )
        .child(button(
            "approval-undo",
            "Undo",
            false,
            state.can_switch(),
            State::revoke_rule,
        ))
}

fn confirm_card(state: &State, request: &ConfirmRequest) -> El {
    col()
        .key("confirm-card")
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label("Confirmation required", 13.0, 650.0, GOLD))
        .child(label(request.prompt.as_str(), 13.0, 500.0, TEXT).wrap_anywhere())
        .child(
            row()
                .w_full()
                .justify_end()
                .gap(8.0)
                .child(button(
                    "confirm-cancel",
                    "Cancel",
                    false,
                    !state.ask_busy,
                    |s: &mut State| s.answer_confirm(false),
                ))
                .child(button(
                    "confirm-ok",
                    "Confirm",
                    true,
                    !state.ask_busy,
                    |s: &mut State| s.answer_confirm(true),
                )),
        )
}

fn question_number(index: usize, total: usize) -> String {
    crate::i18n::fill(
        "Question {index} of {total}",
        &[
            ("index", &index.saturating_add(1).to_string()),
            ("total", &total.to_string()),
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

fn clarify_card(form: &ClarifyForm) -> El {
    let step = form.current();
    let question = &step.question;
    let enabled = form.enabled();
    let heading = if form.total > 1 {
        question_number(form.offset + form.at, form.total)
    } else {
        crate::i18n::tr("Question")
    };
    let mut card = col()
        .key("clarify-card")
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label(heading, 13.0, 650.0, GOLD));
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
    if question.multi_select {
        card = card
            .child(label("Select all that apply", 11.5, 500.0, MUTED).key("clarify-multi-hint"));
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
    let answer = text_input(&step.text, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("clarify-answer")
        .label(crate::i18n::tr("Answer"))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::tr(if question.choices().is_empty() {
                "Type an answer"
            } else {
                "Add your own answer"
            }),
            color(MUTED),
        )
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
        actions = actions.child(button("clarify-back", "Back", false, enabled, move |s| {
            s.jump_clarify(at - 1)
        }));
    }
    let forward = if !form.last() {
        "Next"
    } else if form.steps.len() > 1 {
        "Submit"
    } else if question.multi_select {
        "Submit answers"
    } else {
        "Answer"
    };
    card.child(
        actions
            .child(button(
                "clarify-skip",
                "Skip",
                false,
                enabled,
                State::skip_clarify,
            ))
            .child(button(
                "clarify-submit",
                forward,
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
        crate::i18n::localize("Paste the credential".into()),
        color(MUTED),
    )
    .on_edit(|s: &mut State| &mut s.credential_value)
    .on_submit(|s: &mut State, _| s.submit_credential());
    if state.ask_busy {
        input = input.disabled(true);
    }
    let mut card = col()
        .key("credential-card")
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label("Credential needed", 13.0, 650.0, GOLD))
        .child(label(request.label.as_str(), 13.0, 600.0, TEXT).wrap_anywhere());
    if !request.note.is_empty() {
        card = card.child(label(request.note.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    }
    if request.replaces {
        card = card.child(label("This replaces the stored value.", 11.5, 500.0, MUTED));
    }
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
                    "Skip",
                    false,
                    !state.ask_busy,
                    State::skip_credential,
                ))
                .child(button(
                    "credential-save",
                    "Save",
                    true,
                    !state.ask_busy,
                    State::submit_credential,
                )),
        );
    card
}

fn user_content(entry: &Entry, folded: bool, expanded: bool) -> El {
    let (body, attachments) = split_attachments(&entry.text);
    // The pictures stand on their own above the question; what is left are
    // the files, which head the sentence the way they headed the draft.
    let files: Vec<&String> = attachments
        .iter()
        .filter(|path| !is_image_path(path))
        .collect();
    let mut content = col().w_full().gap(6.0);
    if !files.is_empty() {
        if files.len() > 2 && !expanded {
            content = content.child(ask_files_button(entry.id, files.len()));
        } else {
            for (index, path) in files.iter().enumerate() {
                content = content.child(attachment_chip(entry.id, index, path));
            }
        }
    }
    if !body.trim().is_empty() {
        let mut body_text = text(body.trim().to_owned())
            .font(TextStyle::new(FS_BODY, 400.0).lh(BODY_LINE))
            .color(color(BUBBLE_ME_FG))
            .wrap_anywhere()
            .selectable(true);
        if folded {
            body_text = body_text.max_lines(ASK_CLIP_LINES);
        }
        content = content.child(body_text);
    }
    content
}

/// The pictures a question carries: each one a button that opens it on its
/// own, the way the web client shows them above the question.
fn ask_photos(state: &State, entry: &Entry) -> Option<El> {
    let (_, attachments) = split_attachments(&entry.text);
    let photos: Vec<&String> = attachments
        .iter()
        .filter(|path| is_image_path(path))
        .collect();
    if photos.is_empty() {
        return None;
    }
    let mut shots = row()
        .key(format!("ask-photos-{}", entry.id))
        .gap(8.0)
        .items_end();
    for path in photos {
        let name = path.rsplit('/').next().unwrap_or(path).to_owned();
        let key = format!("ask-photo-{}-{}", entry.id, name);
        let Some(pixels) = state.pictures.get(path) else {
            // The picture has not arrived yet, so its name stands in for it.
            shots = shots.child(
                row()
                    .key(key)
                    .label(name.as_str())
                    .h(28.0)
                    .px(10.0)
                    .center()
                    .radius(6.0)
                    .fill(color(BASE))
                    .child(label(name.as_str(), 11.5, 500.0, MUTED)),
            );
            continue;
        };
        let opened = pixels.clone();
        let shown = name.clone();
        shots = shots.child(
            el().key(key)
                .label(name.as_str())
                .role("button")
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .w(150.0)
                .h(150.0)
                .radius(8.0)
                .fill(color(BASE))
                .pixels_fit(pixels, SurfaceFit::Fit)
                .on_press(move |s: &mut State| {
                    s.open_lightbox(opened.clone(), shown.clone());
                }),
        );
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
        .w_full()
        .center_y()
        .gap(6.0)
        .px(8.0)
        .py(4.0)
        .radius(6.0)
        .fill(color(BUBBLE_ATT))
        .hover_fill(color(BUBBLE_ATT_ON))
        .transition(appear())
        .child(glyph(&icons::FILE_01, 12.0, BUBBLE_ATT_INK))
        .child(
            label(name.as_str(), 12.0, 600.0, BUBBLE_ATT_INK)
                .shrink()
                .truncate(),
        )
        .child(
            mono_label(path, 10.5, 450.0, BUBBLE_ATT_INK)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        )
        .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.desk_open_path(&target);
        })
}

/// The button that shows every file a question carries.
fn ask_files_button(id: u64, count: usize) -> El {
    let text = format!("{count} {}", crate::i18n::tr("files"));
    row()
        .key(format!("ask-files-{id}"))
        .role("button")
        .label(crate::i18n::localize("Show every attachment".into()))
        .focusable(true)
        .h(22.0)
        .px(7.0)
        .gap(5.0)
        .radius(6.0)
        .hover_fill(color(BUBBLE_ATT))
        .child(glyph(&icons::FILE_01, 12.0, BUBBLE_ATT_INK))
        .child(label(text.as_str(), 12.0, 550.0, BUBBLE_ATT_INK))
        .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.toggle_ask_files(id);
        })
}

/// The button under a long question: it opens the rest of it, or folds it
/// back to what the transcript shows at once.
fn ask_clip_button(id: u64, open: bool) -> El {
    let text = if open {
        "Collapse"
    } else {
        "Show full message"
    };
    row()
        .key(format!("ask-clip-{id}"))
        .role("button")
        .label(crate::i18n::localize(text.into()))
        .focusable(true)
        .h(22.0)
        .px(7.0)
        .gap(5.0)
        .radius(6.0)
        .hover_fill(color(WASH))
        .child(label(text, 12.0, 550.0, MUTED))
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
                    "Back",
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
                    "Use template",
                    true,
                    true,
                    move |s: &mut State| s.pick_template(&pick_name),
                )),
        );
        if state.template_pages_busy {
            panel = panel.child(label("Rendering pages...", 12.5, 500.0, MUTED));
        } else if let Some(pages) = &state.template_pages {
            if pages.is_empty() {
                panel = panel.child(label(
                    "No page previews are available for this template.",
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
                            "Previous",
                            false,
                            index > 0,
                            State::template_page_prev,
                        ))
                        .child(label(
                            crate::i18n::fill(
                                "Page {index} of {total}",
                                &[
                                    ("index", &(index + 1).to_string()),
                                    ("total", &total.to_string()),
                                ],
                            ),
                            12.0,
                            500.0,
                            MUTED,
                        ))
                        .child(button(
                            "template-next",
                            "Next",
                            false,
                            index + 1 < total,
                            State::template_page_next,
                        ))
                        .child(label(
                            format!("{} ({})", template.name, file_size(template.size)),
                            11.5,
                            450.0,
                            MUTED,
                        )),
                );
            }
        } else {
            panel = panel.child(label("Rendering pages...", 12.5, 500.0, MUTED));
        }
        return panel;
    }
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .child(label("Templates", 12.5, 600.0, MUTED))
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
                        "Close",
                        false,
                        true,
                        State::toggle_templates,
                    )),
            ),
    );
    if let Some(status) = &state.templates_status {
        panel = panel.child(label(status.as_str(), 12.0, 500.0, MUTED).wrap_anywhere());
    }
    match &state.templates {
        None => {
            panel = panel.child(label(
                if state.templates_busy {
                    "Loading templates..."
                } else {
                    "Templates have not been loaded."
                },
                12.5,
                500.0,
                MUTED,
            ));
        }
        Some(_) if !state.templates_available => {
            panel = panel.child(label(
                "Deck templates are not available on this gateway.",
                12.5,
                500.0,
                MUTED,
            ));
        }
        Some(rows) if rows.is_empty() => {
            panel = panel.child(label(
                "No deck templates are installed.",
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

fn orb_ball(name: &str, own: bool, left: f32, key: String) -> El {
    el().key(key)
        .absolute(left, 0.0)
        .size(ORB_D, ORB_D)
        .radius(ORB_D / 2.0)
        .fill(color(PLATE))
        .border_sides([1.5; 4], color(if own { GOLD } else { AMBER_DP }))
        .center()
        .a11y_hidden()
        .child(label(
            orb_monogram(name),
            10.5,
            650.0,
            Tone::fixed(0x2b2620),
        ))
}

fn subagent_orbs(orbs: &[SubagentOrb]) -> Option<El> {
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
        crate::i18n::fill("1 subagent running: {names}", &[("names", &names)])
    } else {
        crate::i18n::fill(
            "{count} subagents running: {names}",
            &[("count", &orbs.len().to_string()), ("names", &names)],
        )
    };
    let width = ORB_STEP * fit as f32 + if more > 0 { ORB_CHIP } else { ORB_OVERLAP };
    let mut stack = row()
        .key("subagent-orbs")
        .role("img")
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
        stack = stack.child(orb_ball(
            orb.name.as_str(),
            orb.own,
            ORB_STEP * index as f32,
            format!("subagent-orb-{}", orb.key),
        ));
    }
    Some(stack)
}

fn live_meter(state: &State, narrow: bool) -> El {
    let waiting = !state.running && state.waiting_for_subagents();
    let retry = state.transient_status();
    let (text, accessible) = if let Some(status) = retry {
        (status.to_owned(), status.to_owned())
    } else if waiting {
        ("Waiting".to_owned(), "Waiting".to_owned())
    } else {
        let started = state.turn_started.unwrap_or(state.clock_s);
        let elapsed_ms = ((state.clock_s - started).max(0.0) * 1000.0) as u64;
        let (verb, clock) = crate::app::live_status(state.turn_verb_seed, elapsed_ms);
        (format!("{verb} | {clock}"), format!("{verb} - {clock}"))
    };
    let mut line = row()
        .w_full()
        .max_w(COLUMN_OUTER)
        .px(GUTTER)
        .pb(4.0)
        .center_y()
        .gap(8.0)
        .child(
            el().size(7.0, 7.0)
                .radius(4.0)
                .fill(color(GOLD))
                .looping(LoopSpec::opacity(1.6, 0.0, 0.35, 1.0)),
        )
        .child(
            mono_label(text, 12.0, 500.0, MUTED)
                .w(if retry.is_some() {
                    if narrow { 220.0 } else { 300.0 }
                } else {
                    150.0
                })
                .truncate(),
        );
    if let Some(orbs) = subagent_orbs(&state.subagent_orbs()) {
        line = line.child(orbs);
    }
    col()
        .key("live-meter")
        .role("status")
        .label(accessible)
        .w_full()
        .items_center()
        .child(line)
}

/// The assistant's thought, as the transcript shows it: a quiet card above the
/// reply it belongs to.
fn thinking_entry_card(entry: &crate::app::Entry) -> El {
    col().w_full().gap(6.0).child(
        col()
            .w_full()
            .max_w(COLUMN)
            .padding(10.0)
            .radius(8.0)
            .fill(color(RAISED))
            .border_sides([1.0; 4], color(RULE))
            .child(label("Thinking", 11.0, 600.0, MUTED))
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
    let text = crate::i18n::fill("Exit code: {code}", &[("code", &code.to_string())]);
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
fn tool_picture(state: &State, id: u64, path: &str, width: Option<f32>) -> El {
    let name = path.rsplit('/').next().unwrap_or(path).to_owned();
    let key = format!("tool-call-image-{id}-{name}");
    match state.pictures.get(path) {
        Some(pixels) => {
            let opened = pixels.clone();
            let shown = name.clone();
            let mut shot = el()
                .key(key)
                .label(name.as_str())
                .role("button")
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .h(200.0)
                .radius(8.0)
                .fill(color(BASE))
                .pixels_fit(pixels, SurfaceFit::Fit)
                .on_press(move |s: &mut State| {
                    s.open_lightbox(opened.clone(), shown.clone());
                });
            shot = match width {
                Some(width) => shot.w(width).h(width),
                None => shot.w_full(),
            };
            shot
        }
        None => row()
            .key(key)
            .label(name.as_str())
            .h(28.0)
            .px(10.0)
            .center()
            .radius(IMAGE_R)
            .fill(color(BASE))
            .child(label(name.as_str(), 11.5, 500.0, MUTED)),
    }
}

/// A heading inside a detail: what the words below it are.
fn detail_head(key: &str) -> El {
    let word = crate::i18n::shared(key).unwrap_or_default();
    label(word.as_str(), 10.5, 600.0, MUTED)
}

/// A tool call in the transcript: what it was called, what it was about,
/// what it changed and whether it worked.
fn tool_entry_card(state: &State, entry: &crate::app::Entry, copied: bool) -> El {
    let Some(call) = &entry.tool else {
        return tool_text_card(&entry.text);
    };
    let mut body = col().w_full().gap(6.0);
    let mut head = row().w_full().gap(8.0).center_y();
    head = head.child(glyph(tool_call_icon(&call.name, call.ok), 13.0, GOLD));
    // A call says what it did, the way the shared catalogue words it.
    if let Some(verb) = crate::app::tool_verb(&call.name) {
        head = head.child(label(verb.as_str(), 12.5, 600.0, GOLD).shrink().truncate());
    } else {
        // A call that came through a server says which one: the wire carries
        // `mcp_acme_search`, and the reader wants "[acme] search".
        let (server, bare) = crate::app::split_mcp_name(&call.name);
        if let Some(server) = server {
            head = head.child(
                mono_label(format!("[{server}]"), 11.5, 600.0, MUTED)
                    .shrink()
                    .truncate(),
            );
        }
        if !bare.is_empty() {
            // A tool name reads as words, the way the web client reads it:
            // "knowledge_search" is a name a reader can say.
            head = head.child(
                label(bare.replace('_', " ").as_str(), 12.5, 600.0, GOLD)
                    .shrink()
                    .truncate(),
            );
        }
    }
    // The name of the file a call was about opens it, the way the web
    // client opens the document a path names.
    let label_text = label(
        call.label.as_str(),
        12.0,
        450.0,
        if call.path.is_some() { LINK } else { MUTED },
    )
    .grow(1.0)
    .shrink()
    .truncate();
    head = head.child(match &call.path {
        Some(path) => {
            let open = path.clone();
            row()
                .key(format!("tool-call-path-{}", entry.id))
                .role("button")
                .label(call.label.as_str())
                .focusable(true)
                .grow(1.0)
                .shrink()
                .min_w(0.0)
                .on_press(move |s: &mut State| s.desk_open_path(&open))
                .child(label_text)
        }
        None => label_text,
    });
    let added: u64 = call.changes.iter().map(|change| change.added).sum();
    let removed: u64 = call.changes.iter().map(|change| change.removed).sum();
    if added > 0 {
        head = head.child(label(format!("+{added}"), 11.5, 600.0, GREEN));
    }
    if removed > 0 {
        head = head.child(label(format!("-{removed}"), 11.5, 600.0, ERROR));
    }
    if !call.ok {
        head = head.child(label("failed", 11.0, 600.0, ERROR));
    }
    // How a question ended: the answer came back, it came back in part, or
    // it never came. The reader wants this without opening the detail.
    if let Some(outcome) = call.ask_user_outcome {
        if let Some(word) = crate::i18n::shared(&format!("gui.qa.{outcome}")) {
            head = head.child(label(word.as_str(), 11.0, 600.0, MUTED).truncate());
        }
    }
    // What the call said, which a reader may want to keep: the words it
    // answered with, or the diff it left behind when it said nothing.
    let said = if call.preview.is_empty() {
        call.diff.clone()
    } else {
        call.preview.clone()
    };
    if !said.is_empty() {
        head = head.child(copy_button(entry.id, "tool-call-copy", said, copied));
    }
    // A command ends by saying how it ended: the exit code is the tool's
    // own last line, and the output a reader wants is the rest of it.
    let (output, exit_code) = crate::app::split_exit_code(&call.preview);
    // The detail waits for the reader, the way the web client holds it back:
    // the row says what the call was, and what it said waits behind a button.
    let open = state.tool_open.contains(&entry.id);
    let has_detail = !call.diff.is_empty() || !call.preview.is_empty() || !call.changes.is_empty();
    if has_detail {
        let id = entry.id;
        head = head.child(caption_button(
            &format!("tool-call-detail-{id}"),
            if open { "Hide details" } else { "Show details" },
            true,
            move |s: &mut State| s.toggle_tool_detail(id),
        ));
    }
    body = body.child(head);
    // The line that says what failed: a reader wants the reason without
    // opening the detail.
    if !call.ok {
        let said = crate::app::first_error_line(&output, 62);
        if !said.is_empty() {
            body = body.child(label(said.as_str(), 11.5, 500.0, ERROR).wrap_anywhere());
        }
    }
    if open {
        // A question the agent asked: the detail says what was asked before
        // it says what came back.
        if let Some(question) = &call.question {
            body = body.child(detail_head("gui.qa.q"));
            body = body.child(
                label(question.as_str(), 11.5, 450.0, MUTED)
                    .wrap_anywhere()
                    .selectable(true),
            );
        }
        // The diff names the files it touches, so the file rows only stand in
        // for a call that changed something without leaving a diff behind.
        if call.diff.is_empty() {
            for change in &call.changes {
                let mut facts = row().w_full().gap(8.0).center_y();
                facts = facts.child(
                    label(
                        crate::app::short_path(&change.path).as_str(),
                        11.5,
                        450.0,
                        MUTED,
                    )
                    .grow(1.0)
                    .shrink()
                    .truncate(),
                );
                if change.added > 0 {
                    facts = facts.child(label(format!("+{}", change.added), 11.5, 500.0, GREEN));
                }
                if change.removed > 0 {
                    facts = facts.child(label(format!("-{}", change.removed), 11.5, 500.0, ERROR));
                }
                body = body.child(facts);
            }
        }
        if !call.diff.is_empty() {
            body = body.child(diff_body(&call.diff, 120));
        }
        // The pictures the call made: the picture is the result, the way
        // the web client shows it instead of the words that describe it.
        if let Some(media) = &call.media {
            if media.images.len() > 1 {
                let mut shots = row().w_full().gap(8.0);
                for path in &media.images {
                    shots = shots.child(tool_picture(state, entry.id, path, Some(160.0)));
                }
                body = body.child(shots);
            } else {
                for path in &media.images {
                    body = body.child(tool_picture(state, entry.id, path, None));
                }
            }
        }
        // The address the call read: the link the web client draws under
        // its output, and the reader can follow it.
        if let Some(url) = &call.url {
            body = body.child(link_chip(entry.id, url));
        }
        // The passages the call read from a knowledge base: the numbered
        // citations the web client draws, each one openable.
        if !call.citations.is_empty() {
            body = body.child(citation_chips(entry.id, &call.citations));
        }
        // The words the tool said, unless the pictures are all of it.
        let mut preview: String = output.lines().take(8).collect::<Vec<&str>>().join("\n");
        // The addresses those words name, read from the lines the reader
        // can see: an address cut in half is not an address.
        let addresses = crate::app::urls_in(&preview);
        if call.truncated {
            preview.push('\u{2026}');
        }
        if !preview.is_empty() && call.media.as_ref().is_none_or(|media| media.says_more) {
            // The answer to a question says so, the way the web client labels
            // what came back.
            if call.question.is_some() {
                body = body.child(detail_head("gui.dtl.output"));
            }
            body = body.child(
                label(preview.as_str(), 11.5, 450.0, MUTED)
                    .wrap_anywhere()
                    .selectable(true),
            );
        }
        // The addresses the output names, each one openable: a reader who
        // reads an address in the words can follow it.
        if !addresses.is_empty() {
            body = body.child(url_chips(entry.id, &addresses));
        }
        // The files the output names, each one openable too.
        let files = crate::app::paths_in(&preview);
        if !files.is_empty() {
            body = body.child(file_chips(entry.id, &files));
        }
        // The exit code as its own chip: the output a reader reads does not
        // have to carry the code in its last line to say how it ended.
        if let Some(code) = exit_code {
            body = body.child(exit_chip(entry.id, code));
        }
    }
    col().w_full().gap(6.0).child(
        col()
            .w_full()
            .max_w(COLUMN)
            .padding(10.0)
            .radius(CARD_R)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(body),
    )
}

/// What a line of a diff is: the file's own text, a line the change
/// added, a line it removed, or the header that opens a run of lines.
#[derive(Clone, Copy, Debug, PartialEq)]
enum DiffKind {
    Context,
    Added,
    Removed,
    Header,
}

/// One line of a diff: what it is, the text it holds, and the line numbers
/// it carries on either side of the change.
struct DiffLine {
    kind: DiffKind,
    text: String,
    old_no: Option<u32>,
    new_no: Option<u32>,
}

/// The lines of a unified diff, read the way a diff reads: what each line
/// is, and the number it holds on the side of the change it belongs to.
fn diff_rows(diff: &str) -> Vec<DiffLine> {
    let source: Vec<&str> = diff.lines().collect();
    // The `---`/`+++` pair in front of a hunk names the file, not two
    // changed lines: a removed line reading `-- note` is written `--- note`,
    // and matching on the prefix alone dropped it, row and count both.
    let mut header = vec![false; source.len()];
    for index in 0..source.len() {
        let names_file = source[index].starts_with("--- ")
            && source
                .get(index + 1)
                .is_some_and(|line| line.starts_with("+++ "))
            && source
                .get(index + 2)
                .is_none_or(|line| line.starts_with("@@"));
        if names_file {
            header[index] = true;
            header[index + 1] = true;
        }
    }
    let mut rows: Vec<DiffLine> = Vec::new();
    let mut old_no: Option<u32> = None;
    let mut new_no: Option<u32> = None;
    for (index, raw) in source.iter().enumerate() {
        if header[index] {
            continue;
        }
        let line = *raw;
        if line.starts_with("@@") {
            if let Some((old, new)) = hunk_header(line) {
                old_no = Some(old);
                new_no = Some(new);
            }
            rows.push(DiffLine {
                kind: DiffKind::Header,
                text: line.to_owned(),
                old_no: None,
                new_no: None,
            });
            continue;
        }
        if let Some(body) = line.strip_prefix('+') {
            let number = new_no;
            new_no = new_no.map(|no| no + 1);
            rows.push(DiffLine {
                kind: DiffKind::Added,
                text: body.to_owned(),
                old_no: None,
                new_no: number,
            });
            continue;
        }
        if let Some(body) = line.strip_prefix('-') {
            let number = old_no;
            old_no = old_no.map(|no| no + 1);
            rows.push(DiffLine {
                kind: DiffKind::Removed,
                text: body.to_owned(),
                old_no: number,
                new_no: None,
            });
            continue;
        }
        let old = old_no;
        let new = new_no;
        old_no = old_no.map(|no| no + 1);
        new_no = new_no.map(|no| no + 1);
        rows.push(DiffLine {
            kind: DiffKind::Context,
            text: line.strip_prefix(' ').unwrap_or(line).to_owned(),
            old_no: old,
            new_no: new,
        });
    }
    rows
}

/// The line numbers a hunk header opens at: the old side and the new side.
fn hunk_header(line: &str) -> Option<(u32, u32)> {
    let rest = line.strip_prefix("@@ ")?;
    let mut fields = rest.split_whitespace();
    let old = fields.next()?.strip_prefix('-')?;
    let new = fields.next()?.strip_prefix('+')?;
    Some((hunk_start(old)?, hunk_start(new)?))
}

/// The number a hunk header starts at, before the count of lines it holds.
fn hunk_start(field: &str) -> Option<u32> {
    field.split(',').next()?.parse().ok()
}

/// The lines of a unified diff, drawn the way a diff reads: each line
/// numbered on the side of the change it belongs to, and signed with what
/// the change did to it.
fn diff_body(diff: &str, limit: usize) -> El {
    let rows = diff_rows(diff);
    let mut body = col().key("diff-rows").w_full().gap(0.0);
    for line in rows.iter().take(limit) {
        let (ink, sign) = match line.kind {
            DiffKind::Header => (GOLD, ""),
            DiffKind::Added => (GREEN, "+"),
            DiffKind::Removed => (ERROR, "-"),
            DiffKind::Context => (TEXT, ""),
        };
        let gutter = match line.new_no.or(line.old_no) {
            Some(no) => format!("{no:>4}"),
            None => "    ".to_owned(),
        };
        body = body.child(
            row()
                .w_full()
                .gap(6.0)
                .child(
                    text(gutter.as_str())
                        .font(TextStyle::new(10.5, 450.0).mono().lh(16.0))
                        .color(color(MUTED))
                        .w(26.0),
                )
                .child(
                    text(sign)
                        .font(TextStyle::new(11.5, 500.0).mono().lh(16.0))
                        .color(color(ink))
                        .w(10.0),
                )
                .child(
                    text(line.text.as_str())
                        .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                        .color(color(ink))
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
    }
    if rows.len() > limit {
        body = body.child(label("[diff truncated]", 11.0, 450.0, MUTED));
    }
    body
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

fn deliverable_entry_card(entry: &crate::app::Entry) -> El {
    let Some(file) = entry.artifact.clone() else {
        let mut lines = entry.text.lines();
        let headline = lines.next().unwrap_or("");
        let rest: Vec<&str> = lines.collect();
        let mut card = col()
            .w_full()
            .max_w(COLUMN)
            .padding(10.0)
            .gap(4.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(AMBER_DP))
            .child(label("Deliverables", 11.0, 600.0, GOLD))
            .child(label(headline, 12.5, 600.0, TEXT).wrap_anywhere());
        for line in rest {
            card = card.child(label(line, 11.5, 450.0, MUTED).wrap_anywhere());
        }
        return col().w_full().gap(6.0).child(card);
    };
    let title = file
        .title
        .as_deref()
        .filter(|title| !title.trim().is_empty())
        .unwrap_or(file.name.as_str());
    let extension = file_extension(&file.name);
    let mut mark = col()
        .size(32.0, 38.0)
        .radius(6.0)
        .fill(color(file_mark_tone(&extension)))
        .center();
    let letters: String = extension.chars().take(4).collect::<String>().to_uppercase();
    if !letters.is_empty() {
        mark = mark.child(label(letters.as_str(), 9.0, 700.0, Tone::fixed(0xf5efe4)));
    }
    let mut caption = col()
        .grow(1.0)
        .min_w(0.0)
        .gap(3.0)
        .child(label(title, 12.5, 600.0, CHAT_FILE_INK).wrap_anywhere());
    if let Some(description) = file
        .description
        .as_deref()
        .filter(|description| !description.trim().is_empty())
    {
        caption = caption.child(label(description, 11.5, 450.0, MUTED).wrap_anywhere());
    }
    let size = crate::app::file_size_label(file.size);
    caption = caption.child(label(size.as_str(), 11.0, 450.0, MUTED));
    let id = entry.id;
    let download_path = file.download_path.clone();
    let download_name = file.name.clone();
    let tile = row()
        .key(format!("artifact-{id}"))
        .role("button")
        .label(title)
        .focusable(true)
        .press_on_return()
        .grow(1.0)
        .min_w(0.0)
        .gap(11.0)
        .center_y()
        .hover_fill(color(WASH))
        .child(mark)
        .child(caption)
        .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.open_deliverable_file(&file);
        });
    // The file the turn produced can be kept: the React transcript hands the
    // reader a download beside the tile, and the native client saves a copy
    // in the downloads folder.
    let mut acts = row().gap(6.0);
    if !download_path.is_empty() {
        let path = download_path.clone();
        let name = download_name.clone();
        acts = acts.child(icon_button(
            &format!("artifact-download-{id}"),
            &icons::DOWNLOAD,
            "Download",
            false,
            true,
            move |s: &mut State| {
                s.request_download(&path, &name);
            },
        ));
    }
    col().w_full().gap(6.0).child(
        col()
            .w_full()
            .max_w(COLUMN)
            .padding(10.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(AMBER_DP))
            .gap(8.0)
            .child(row().w_full().gap(8.0).center_y().child(tile).child(acts)),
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
                s.open_dag_run(&id);
            } else {
                s.open_subagents();
                s.set_subagents_tab(SubagentsTab::Calls);
                s.select_subagent(&id);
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
    let from = if delivery.kind == "dag" {
        label("Task graph", 12.0, 600.0, GOLD)
    } else if let Some(agent) = delivery.agent.as_deref().filter(|agent| !agent.is_empty()) {
        row()
            .gap(6.0)
            .center_y()
            .child(label("From", 12.0, 600.0, GOLD))
            .child(label(agent, 12.0, 600.0, GOLD))
    } else {
        label("From a subagent", 12.0, 600.0, GOLD)
    };
    let mut card = col()
        .w_full()
        .max_w_frac(BUBBLE_MAX)
        .padding(12.0)
        .gap(7.0)
        .items_start()
        .radius(CARD_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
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
        let toggle = if open { "Collapse" } else { "What came back" };
        card = card.child(
            row()
                .key(format!("delivery-toggle-{id}"))
                .role("button")
                .label(crate::i18n::localize(toggle.into()))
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
            // A graph's receipt is a table of the nodes it ran, not a wall of
            // machine lines: the web client reads it that way.
            let receipt = if delivery.kind == "dag" {
                crate::app::graph_receipt(&delivery.body)
            } else {
                None
            };
            match receipt {
                Some(receipt) => {
                    card = card.child(receipt_rows(&receipt.nodes));
                    if let Some(dir) = &receipt.run_dir {
                        card = card.child(label(dir.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
                    }
                    if !receipt.said.is_empty() {
                        card = card.child(
                            label(receipt.said.as_str(), 12.0, 500.0, MUTED).wrap_anywhere(),
                        );
                    }
                }
                None => {
                    card = card
                        .child(label(delivery.body.as_str(), 12.0, 500.0, MUTED).wrap_anywhere())
                }
            }
            if delivery.truncated {
                card = card.child(label(
                    "Showing the first 20,000 characters. Open the run to read the full output.",
                    11.5,
                    450.0,
                    MUTED,
                ));
            }
        }
    }
    col().w_full().items_end().gap(7.0).child(card)
}

/// A note the runtime wrote in place of the model's answer: what it
/// decided, and whatever it had to say about it.
fn notice_entry_card(entry: &crate::app::Entry) -> El {
    let detail = entry
        .notice
        .as_ref()
        .map(|notice| notice.detail.as_str())
        .unwrap_or_default();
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
                    label(entry.text.as_str(), 12.0, 500.0, MUTED)
                        .grow(1.0)
                        .wrap_anywhere(),
                ),
        );
    if !detail.trim().is_empty() {
        card = card.child(label(detail, 11.5, 450.0, MUTED).wrap_anywhere());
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

fn runtime_chip(turn: &crate::app::RuntimeTurn) -> El {
    let title = runtime_origin_title(&turn.origin);
    let mut chip = row()
        .key(format!("runtime-chip-{}", turn.id))
        .gap(6.0)
        .center_y()
        .child(glyph(&icons::CLOCK, 12.0, GOLD))
        .child(label(title, 11.5, 600.0, GOLD));
    if !turn.note.trim().is_empty() {
        chip = chip.child(label(turn.note.as_str(), 11.0, 450.0, MUTED));
    }
    chip
}

fn model_chip_label(state: &State) -> String {
    if let Some((model, _)) = state.draft.as_ref().and_then(|draft| draft.model.as_ref()) {
        return model.rsplit('/').next().unwrap_or(model).to_owned();
    }
    if let Some(options) = &state.models
        && !options.model.is_empty()
    {
        let short = options.model.rsplit('/').next().unwrap_or(&options.model);
        return short.to_owned();
    }
    if state.model_busy {
        "Loading model...".into()
    } else {
        "Model".into()
    }
}

fn tier_label(option: &crate::protocol::SessionModeOption) -> String {
    if let Some(name) = option.name.as_deref().filter(|name| !name.is_empty()) {
        return name.to_owned();
    }
    match option.id.as_str() {
        "medium" => crate::i18n::tr("Tier Light"),
        "high" => crate::i18n::tr("Standard"),
        "max" => crate::i18n::tr("Max"),
        other => {
            let mut chars = other.chars();
            match chars.next() {
                Some(first) => first.to_uppercase().collect::<String>() + chars.as_str(),
                None => other.to_owned(),
            }
        }
    }
}

fn effort_label(id: &str) -> String {
    match id {
        "minimal" => crate::i18n::tr("Minimal"),
        "low" => crate::i18n::tr("Low"),
        "medium" => crate::i18n::tr("Medium"),
        "high" => crate::i18n::tr("High"),
        "xhigh" => crate::i18n::tr("Extra high"),
        "max" => crate::i18n::tr("Max"),
        other => other.to_owned(),
    }
}

fn model_picker(state: &State) -> El {
    let search = text_input(&state.model_search, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("model-search")
        .label(crate::i18n::localize("Search models".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Search models".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.model_search);
    let mut panel = col()
        .key("model-picker")
        .w_full()
        .padding(10.0)
        .gap(8.0)
        .radius(POPOVER_R)
        .fill(color(PAPER))
        .box_shadow(popover_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear())
        .child(search);
    if !state.tier_options.is_empty() {
        let mut options = row().gap(6.0);
        for option in &state.tier_options {
            let id = option.id.clone();
            options = options.child(button(
                &format!("tier-{}", option.id),
                &tier_label(option),
                state.tier_mode.as_deref() == Some(option.id.as_str()),
                !state.session_options_busy,
                move |s: &mut State| s.set_tier(&id),
            ));
        }
        panel = panel
            .child(label("Mode", 11.0, 600.0, MUTED))
            .child(options);
    }
    if !state.effort_options.is_empty() {
        let mut options = row().gap(6.0);
        options = options.child(button(
            "effort-default",
            "Default",
            state.effort.is_none(),
            !state.session_options_busy,
            |s: &mut State| s.set_effort(None),
        ));
        for option in &state.effort_options {
            let id = option.clone();
            options = options.child(button(
                &format!("effort-{option}"),
                &effort_label(option),
                state.effort.as_deref() == Some(option.as_str()),
                !state.session_options_busy,
                move |s: &mut State| s.set_effort(Some(id.clone())),
            ));
        }
        panel = panel
            .child(label("Reasoning effort", 11.0, 600.0, MUTED))
            .child(options);
    }
    let query = state.model_search.text.trim().to_lowercase();
    let mut list = col()
        .key("model-list")
        .w_full()
        .max_h(250.0)
        .scroll(ScrollSpec::default())
        .gap(8.0);
    let mut any = false;
    if let Some(options) = &state.models {
        for provider in &options.providers {
            let matches: Vec<&String> = provider
                .models
                .iter()
                .filter(|model| {
                    if query.is_empty() || model.to_lowercase().contains(&query) {
                        return true;
                    }
                    if provider.name.to_lowercase().contains(&query) {
                        return true;
                    }
                    provider.model_labels.get(*model).is_some_and(|facts| {
                        facts.label.to_lowercase().contains(&query)
                            || facts
                                .description
                                .as_deref()
                                .unwrap_or("")
                                .to_lowercase()
                                .contains(&query)
                            || facts.kind.to_lowercase().contains(&query)
                            || facts
                                .capabilities
                                .iter()
                                .any(|cap| cap.to_lowercase().contains(&query))
                    })
                })
                .collect();
            if matches.is_empty() {
                continue;
            }
            any = true;
            let mut group = col().w_full().gap(2.0).child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .child(provider_mark(&provider.name, &provider.slug, 16.0))
                    .child(label(
                        format!("{} ({})", provider.name, provider.slug),
                        10.5,
                        600.0,
                        MUTED,
                    )),
            );
            for model in matches {
                group = group.child(model_row(state, provider, model));
            }
            list = list.child(group);
        }
    }
    if any {
        panel = panel.child(list.scroll_bar_styled(overlay_bar()));
    } else if state.model_busy {
        panel = panel.child(label("Loading models...", 12.0, 500.0, MUTED));
    } else {
        panel = panel.child(label("No matching models.", 12.0, 500.0, MUTED));
    }
    panel.child(row().w_full().justify_end().child(button(
        "model-picker-close",
        "Close",
        false,
        true,
        State::close_model_picker,
    )))
}

fn queued_rows(state: &State) -> Option<El> {
    let session = state.selected.as_ref().map(|entry| entry.id.as_str());
    let queue = state.queued_for(session);
    if queue.is_empty() {
        return None;
    }
    let mut list = col()
        .key("queued-messages")
        .w_full()
        .gap(3.0)
        .transition(appear());
    for (index, item) in queue.iter().enumerate() {
        let text = &item.text;
        if state.queue_edit_index == Some(index) {
            let editor = text_input(&state.queue_edit_text, TextStyle::new(12.5, 450.0).lh(18.0))
                .key("queue-edit")
                .label(crate::i18n::localize("Edit queued message".into()))
                .grow(1.0)
                .min_w(0.0)
                .h(32.0)
                .px(8.0)
                .color(color(TEXT))
                .on_edit(|s: &mut State| &mut s.queue_edit_text)
                .on_submit(|s: &mut State, _| s.commit_queue_edit());
            list = list.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .padding(5.0)
                    .radius(6.0)
                    .fill(color(BASE))
                    .border_sides([1.0; 4], color(RULE))
                    .child(editor)
                    .child(button(
                        &format!("queue-save-{index}"),
                        "Save",
                        true,
                        true,
                        State::commit_queue_edit,
                    ))
                    .child(button(
                        &format!("queue-cancel-{index}"),
                        "Cancel",
                        false,
                        true,
                        State::cancel_queue_edit,
                    )),
            );
        } else {
            let edit_index = index;
            let remove_index = index;
            list = list.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .padding(6.0)
                    .radius(6.0)
                    .fill(color(BASE))
                    .border_sides([1.0; 4], color(RULE))
                    .child(
                        label(text.as_str(), 12.0, 450.0, MUTED)
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    )
                    .child(button(
                        &format!("queue-edit-{index}"),
                        "Edit",
                        false,
                        true,
                        move |s: &mut State| s.begin_edit_queued(edit_index),
                    ))
                    .child(button(
                        &format!("queue-remove-{index}"),
                        "Remove",
                        false,
                        true,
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

/// The bases a conversation may search: the reader's choice, and the only
/// way material reaches the search tool, so a model cannot reach what nobody
/// offered it.
fn knowledge_menu(state: &State) -> El {
    let mut panel = col()
        .key("knowledge-menu")
        .w_full()
        .padding(10.0)
        .gap(7.0)
        .radius(POPOVER_R)
        .fill(color(PAPER))
        .box_shadow(popover_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear());
    let Some(bases) = state.knowledge_bases.as_ref() else {
        return panel.child(label(
            crate::i18n::tr("Reading the bases..."),
            12.5,
            500.0,
            MUTED,
        ));
    };
    if bases.is_empty() {
        return panel.child(label(
            crate::i18n::tr("No knowledge bases yet"),
            12.5,
            500.0,
            MUTED,
        ));
    }
    for base in bases {
        let id = base.id.clone();
        let picked = state.knowledge_pick.contains(&id);
        let documents = base.documents.to_string();
        panel = panel.child(
            row()
                .key(format!("knowledge-base-{id}"))
                .role("menuitemcheckbox")
                .checked(picked)
                .label(base.name.as_str())
                .focusable(true)
                .w_full()
                .gap(9.0)
                .h(24.0)
                .px(6.0)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(if picked {
                    glyph(&icons::TICK, 13.0, GOLD)
                } else {
                    el().size(13.0, 13.0)
                })
                .child(
                    label(base.name.as_str(), 12.5, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(
                    crate::i18n::fill("{n} documents", &[("n", &documents)]),
                    11.5,
                    500.0,
                    MUTED,
                ))
                .on_press(move |s: &mut State| s.toggle_knowledge_base(&id)),
        );
    }
    panel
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

/// The chip that says which tier a conversation runs in. The name is on the
/// chip, and the accessible name says what the name is about.
fn permission_chip(state: &State, compact: bool) -> El {
    let tier = state.permission_tier();
    let name = crate::i18n::tr(tier.name);
    let aria = crate::i18n::fill("Permission: {mode}", &[("mode", &name)]);
    let ink = if tier.risk { ERROR } else { TEXT };
    let mut control = row()
        .key("permission-chip")
        .role("button")
        .label(aria.as_str())
        .focusable(true)
        .h(36.0)
        .px(if compact { 10.0 } else { 13.0 })
        .gap(7.0)
        .center()
        .radius(CTL_R)
        .fill(color(PANEL))
        .hover_fill(color(WASH))
        .press_fill(color(SELECTED))
        .press_scale(0.97)
        .child(glyph(perm_icon(tier.id), 15.0, ink));
    if !compact {
        control = control.child(label(name.as_str(), 13.0, 600.0, ink).truncate());
    }
    control
        .help(crate::i18n::tr(tier.sub))
        .on_press(State::toggle_permission_menu)
}

/// The chip that names the model. The name is cut when the bar is tight: a
/// name that runs over its neighbours is worth less than a shorter one, and
/// the model can be read in full from the picker.
fn model_chip(state: &State, compact: bool) -> El {
    let title = model_chip_label(state);
    let open = state.model_picker_open;
    let (bg, hover, ink) = if open {
        (GO, GO_HOVER, GO_INK)
    } else {
        (PANEL, WASH, TEXT)
    };
    let mut control = row()
        .key("model-chip")
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .h(36.0)
        .px(if compact { 10.0 } else { 13.0 })
        .center()
        .radius(CTL_R)
        .fill(color(bg))
        .hover_fill(color(hover))
        .press_fill(color(if open { GO_PRESS } else { SELECTED }))
        .press_scale(0.97)
        .shrink()
        .min_w(0.0)
        .child(label(title.as_str(), 13.0, 600.0, ink).truncate());
    if compact {
        control = control.max_w(150.0);
    }
    control
        .help(crate::i18n::localize(
            "Choose model, mode and reasoning effort".into(),
        ))
        .on_press(State::toggle_model_picker)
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
fn context_ring(state: &State) -> Option<El> {
    if state.context_max == 0 {
        return None;
    }
    let pct = state.context_pct();
    let body = context_ring_body(pct);
    let icon = rune::Icon::from_restricted_svg(format!("context-{pct}"), &body).ok()?;
    Some(rune::icon(icon, 14.0).color(color(context_ink(pct))))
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
fn context_chip(state: &State, compact: bool) -> Option<El> {
    let ring = context_ring(state)?;
    let pct = state.context_pct();
    let used = fmt_tokens(state.context_used);
    let max = fmt_tokens(state.context_max);
    let tip = crate::i18n::fill(
        "Context {used}/{max} {pct}%",
        &[("used", &used), ("max", &max), ("pct", &pct.to_string())],
    );
    let mut control = row()
        .key("context-chip")
        .role("button")
        .label(tip.as_str())
        .focusable(true)
        .gap(if compact { 0.0 } else { 5.0 })
        .center_y()
        .child(ring);
    if !compact {
        control = control.child(label(&format!("{pct}%"), 11.5, 600.0, context_ink(pct)));
    }
    Some(control.help(tip).on_press(State::toggle_context_menu))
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
    use super::{search_count_text, search_empty_text};
    use crate::app::State;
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
mod skills_tests {
    use super::{
        ExtSkill, skill_dir_path, skill_files, skill_install_line, skill_list_count, skill_matches,
    };
    use crate::protocol::{SkillDetailInfo, SkillInstall};

    fn skill(name: &str, description: &str, source: &str, blocked: bool) -> ExtSkill {
        ExtSkill {
            name: name.into(),
            description: description.into(),
            source: source.into(),
            always: false,
            hub: false,
            hub_id: String::new(),
            blocked,
        }
    }

    #[test]
    fn a_skill_matches_by_name_or_description_ignoring_case() {
        let pdf = skill(
            "pdf-review",
            "Read a PDF and summarise what it says.",
            "workspace",
            false,
        );
        assert!(skill_matches("", &pdf));
        assert!(skill_matches("PDF", &pdf));
        assert!(skill_matches("summar", &pdf));
        assert!(!skill_matches("vision", &pdf));
    }

    #[test]
    fn the_count_says_when_only_some_are_on() {
        let on = skill("a", "", "builtin", false);
        let off = skill("b", "", "builtin", true);
        assert_eq!(skill_list_count(&[&on, &off]), "1 of 2 on");
        assert_eq!(skill_list_count(&[&on]), "1");
    }

    #[test]
    fn the_skill_directory_is_the_manifest_path_trimmed() {
        assert_eq!(
            skill_dir_path("/tmp/skills/pdf-review/SKILL.md"),
            "/tmp/skills/pdf-review"
        );
        assert_eq!(
            skill_dir_path("/tmp/skills/pdf-review/"),
            "/tmp/skills/pdf-review"
        );
        assert_eq!(skill_dir_path(""), "");
    }

    #[test]
    fn a_skill_without_files_names_its_manifest() {
        assert_eq!(skill_files(&[]), vec!["SKILL.md".to_owned()]);
        let files = vec!["SKILL.md".to_owned(), "notes.md".to_owned()];
        assert_eq!(skill_files(&files), files);
    }

    #[test]
    fn the_install_line_names_the_trigger_and_safety_score() {
        crate::i18n::set_language("en");
        let info = SkillDetailInfo {
            install: Some(SkillInstall {
                installed_at: None,
                version: "v1".into(),
                trigger: "use_skill".into(),
                score_safety: Some(0.9),
            }),
            ..SkillDetailInfo::default()
        };
        assert_eq!(
            skill_install_line(&info).as_deref(),
            Some("Installed in a session - Safety 0.9")
        );
    }
}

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
    let of = crate::i18n::fill("of {max} tokens", &[("max", &max)]);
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
                crate::i18n::tr("Context window").as_str(),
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
            crate::i18n::tr("System prompt").as_str(),
            parts.system,
            false,
        ));
        card = card.child(ctx_row(
            "tools",
            "tools",
            crate::i18n::tr("Tools").as_str(),
            parts.tools + parts.tool_calls,
            false,
        ));
        card = card.child(ctx_row(
            "tool-prompt",
            "tools",
            crate::i18n::tr("Tool prompt").as_str(),
            parts.tools,
            true,
        ));
        card = card.child(ctx_row(
            "tool-calls",
            "tool_calls",
            crate::i18n::tr("Tool calls").as_str(),
            parts.tool_calls,
            true,
        ));
        card = card.child(ctx_row(
            "reasoning",
            "reasoning",
            crate::i18n::tr("Reasoning").as_str(),
            parts.reasoning,
            false,
        ));
        card = card.child(ctx_row(
            "conversation",
            "conversation",
            crate::i18n::tr("Messages").as_str(),
            parts.conversation,
            false,
        ));
        card = card.child(ctx_row(
            "files",
            "files",
            crate::i18n::tr("Files").as_str(),
            parts.files,
            false,
        ));
        card = card.child(ctx_row(
            "memory",
            "memory",
            crate::i18n::tr("Memory").as_str(),
            parts.memory,
            false,
        ));
        card = card.child(ctx_row(
            "skills",
            "skills",
            crate::i18n::tr("Skills").as_str(),
            parts.skills,
            false,
        ));
        card = card.child(
            label(
                crate::i18n::tr(
                    "The engine's measurement of this turn's prompt, without the reply.",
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
                crate::i18n::tr("The breakdown appears after the next turn.").as_str(),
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
                crate::i18n::fill("{n} left", &[("n", &left)]).as_str(),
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
        .label(crate::i18n::tr("Context window"))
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
    row()
        .key("move-on-bar")
        .w_full()
        .gap(8.0)
        .center_y()
        .px(10.0)
        .py(7.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(GOLD))
        .transition(appear())
        .child(label("Move on", 11.5, 650.0, GOLD))
        .child(label(title.as_str(), 12.5, 620.0, TEXT))
        .child(label(group.as_str(), 11.0, 500.0, MUTED))
        .child(
            label(summary.as_str(), 12.0, 450.0, MUTED)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        )
        .child(button(
            "move-on-clear",
            "Put away",
            false,
            true,
            State::clear_move_on,
        ))
}

/// The seam on the composer's top edge: the reader drags it to make the
/// field taller, the way the web client's composer is resized.
fn composer_grip(state: &State) -> El {
    let start = state.composer_height;
    row()
        .key("composer-grip")
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .h(7.0)
        .justify_center()
        .hit()
        .cursor(rune::Cursor::ResizeRow)
        .help(crate::i18n::localize("Drag to resize the composer".into()))
        .child(el().w(34.0).h(2.0).radius(1.0).fill(color(RULE)))
        .on_drag(move |s: &mut State, d: &mut rune::Drag, _| {
            if d.phase == rune::Phase::Down {
                d.set_data_rect([start, 0.0, 0.0, 0.0]);
            } else {
                let start = d.data_rect()[0];
                s.resize_composer(start, d.dy);
            }
        })
}

fn composer_working(state: &State, pending: usize) -> bool {
    !state.tools.is_empty()
        || state.opening
        || state.stopping
        || state.running
        || state.sending
        || pending > 0
}

fn composer(state: &State, limit: f32, layout: Layout) -> El {
    let narrow = layout.narrow();
    let compact = compact_dock(layout, state);
    let dock_width = layout.chat_width(state) - GUTTER * 2.0;
    let typing = layout.keyboard > 0.5;
    let mut footer = col()
        .key("composer-area")
        .w_full()
        .max_w(COLUMN_OUTER)
        .px(GUTTER)
        .pt(if typing { 6.0 } else { 10.0 })
        .pb(if typing { 6.0 } else { 22.0 })
        .gap(if narrow { 6.0 } else { 9.0 });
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
        asks = asks.child(clarify_card(form));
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
    if has_asks {
        footer = footer.child(
            col()
                .key("composer-asks")
                .w_full()
                .max_h(360.0)
                .scroll(ScrollSpec::default())
                .transition(appear())
                .child(asks),
        );
    }
    if let Some(pending) = state.approval_for() {
        footer = footer.child(approval(state, pending));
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
                .child(label("Clear this conversation?", 13.0, 650.0, GOLD))
                .child(
                    label(
                        "This wipes the messages in this session; the session itself stays.",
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
                            "Cancel",
                            false,
                            true,
                            State::cancel_clear,
                        ))
                        .child(button(
                            "clear-confirm",
                            "Clear conversation",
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
    let mut editor = text_input(&state.composer, TextStyle::new(FS_BODY, 400.0).lh(22.0))
        .key("composer")
        .on_focus_change(|s: &mut State, focused, _| s.composer_focused = focused)
        .label(crate::i18n::localize("Message to Raven".into()))
        .w_full()
        .min_h(state.composer_height.min(limit))
        .px(10.0)
        .py(7.0)
        .color(color(COMPOSER_INK))
        .placeholder(
            crate::i18n::localize("Message Raven".into()),
            color(COMPOSER_PH),
        )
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
    let pending = state.attachments_pending();
    let working = composer_working(state, pending);
    let note = if let Some(tool) = state.tools.values().next() {
        crate::i18n::tr("Running {tool}").replace("{tool}", &tool.name)
    } else if state.opening {
        crate::i18n::localize("Opening session".into())
    } else if state.stopping {
        crate::i18n::localize("Stopping turn".into())
    } else if state.running {
        crate::i18n::localize("Turn in progress".into())
    } else if state.sending {
        crate::i18n::localize("Sending message".into())
    } else if pending == 1 {
        crate::i18n::localize("Uploading 1 attachment".into())
    } else if pending > 1 {
        crate::i18n::tr("Uploading {pending} attachments")
            .replace("{pending}", &pending.to_string())
    } else if state.attachments.len() == 1 {
        crate::i18n::localize("1 attachment staged".into())
    } else if state.attachments.len() > 1 {
        crate::i18n::tr("{count} attachments staged")
            .replace("{count}", &state.attachments.len().to_string())
    } else {
        crate::i18n::localize("Return to send".into())
    };
    let primary = if state.running {
        row()
            .gap(8.0)
            .child(button(
                "stop",
                "Stop",
                false,
                state.can_switch() && state.turn.is_some(),
                State::stop,
            ))
            .child(button(
                "queue",
                "Queue",
                false,
                state.can_queue(),
                State::queue_message,
            ))
            .child(button(
                "inject",
                "Inject",
                true,
                state.can_inject(),
                State::send,
            ))
    } else {
        button("send", "Send", true, state.can_send(), State::send)
    };
    let note_el = label(note, 12.0, 500.0, MUTED)
        .key("composer-note")
        .shrink_by(4.0)
        .truncate();
    let mut panel = col()
        .key("composer-panel")
        .w_full()
        .padding(8.0)
        .gap(5.0)
        .radius(COMPOSER_R)
        .backdrop_blur(50.0)
        .fill(color(if state.drop_active {
            SET_ACCENT_WASH
        } else {
            COMPOSER_BG
        }))
        .shadow(
            0.0,
            if state.composer_focused { 24.0 } else { 20.0 },
            color(COMPOSER_SH),
        )
        .border_sides(
            if state.drop_active {
                [1.0; 4]
            } else {
                [0.5; 4]
            },
            color(if state.drop_active {
                AMBER
            } else {
                COMPOSER_LINE
            }),
        );
    panel = panel.child(composer_grip(state));
    if state.drop_active {
        panel = panel.child(label("Drop files to attach", 12.0, 600.0, GOLD));
    }
    let slash_rows = composer_slash_rows(&state.composer.text);
    if !slash_rows.is_empty() {
        let mut list = col().w_full().gap(4.0).transition(appear());
        for (command, help) in slash_rows {
            list = list.child(
                button(
                    &format!("slash-{}", &command[1..]),
                    &format!("{command} - {}", crate::i18n::tr(help)),
                    false,
                    true,
                    move |s: &mut State| s.run_slash(command),
                )
                .w_full(),
            );
        }
        panel = panel.child(list);
    }
    if state.model_picker_open {
        panel = panel.child(model_picker(state));
    }
    if state.knowledge_menu_open {
        panel = panel.child(knowledge_menu(state));
    }
    if state.permission_menu_open {
        panel = panel.child(permission_menu(state));
    }
    if state.templates_open {
        panel = panel.child(templates_panel(state));
    }
    if state.attach_open {
        let mut path_input = text_input(&state.attach_input, TextStyle::new(13.0, 450.0).lh(19.0))
            .key("attach-path")
            .label(crate::i18n::localize("Attachment path".into()))
            .w_full()
            .h(34.0)
            .px(9.0)
            .color(color(TEXT))
            .placeholder(
                crate::i18n::localize("File path on the gateway host".into()),
                color(MUTED),
            )
            .on_edit(|s: &mut State| &mut s.attach_input)
            .on_submit(|s: &mut State, _| s.add_attachment());
        if state.connection != Connection::Online {
            path_input = path_input.disabled(true);
        }
        panel = panel.child(
            col()
                .w_full()
                .gap(4.0)
                .transition(appear())
                .child(label("Attach by path", 12.0, 600.0, MUTED))
                .child(
                    col()
                        .w_full()
                        .radius(6.0)
                        .fill(color(BASE))
                        .border_sides([1.0; 4], color(RULE))
                        .child(path_input),
                )
                .child(
                    label(
                        "Enter an absolute path or one relative to the workspace. The file must exist on the gateway host; use Attach to upload a local file instead.",
                        11.0,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                )
                .child(
                    row()
                        .w_full()
                        .justify_end()
                        .gap(6.0)
                        .child(button(
                            "attach-cancel",
                            "Cancel",
                            false,
                            true,
                            State::cancel_attach,
                        ))
                        .child(button(
                            "attach-add",
                            "Add",
                            true,
                            true,
                            State::add_attachment,
                        )),
                ),
        );
    }
    if let Some(status) = &state.attach_status {
        panel = panel.child(label(status.as_str(), 12.0, 500.0, ERROR).wrap_anywhere());
    }
    if !state.attachments.is_empty() {
        let mut tray = col()
            .w_full()
            .gap(3.0)
            .max_h(110.0)
            .scroll(ScrollSpec::default());
        for (index, attachment) in state.attachments.iter().enumerate() {
            let remove_index = index;
            let mut item = row()
                .w_full()
                .center_y()
                .gap(8.0)
                .px(6.0)
                .py(3.0)
                .radius(5.0)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE));
            // A picture waiting to go says what it looks like, and pressing
            // it opens it on its own.
            if let Some(pixels) = state.pictures.get(&attachment.path) {
                let shown = attachment.name.clone();
                let opened = pixels.clone();
                item = item.child(
                    el().key(format!("attach-picture-{index}"))
                        .role("button")
                        .label(shown.as_str())
                        .focusable(true)
                        .cursor(rune::Cursor::Pointer)
                        .size(38.0, 38.0)
                        .radius(5.0)
                        .pixels_fit(pixels, SurfaceFit::Fill)
                        .on_press(move |s: &mut State| {
                            s.open_lightbox(opened.clone(), shown.clone());
                        }),
                );
            }
            item = item
                .child(
                    label(attachment.name.as_str(), 12.0, 600.0, TEXT)
                        .shrink()
                        .truncate(),
                )
                .child(
                    label(
                        if attachment.uploading {
                            "uploading...".to_owned()
                        } else if let Some(size) = attachment.size {
                            format!("{} ({})", attachment.path, file_size(size))
                        } else {
                            attachment.path.clone()
                        },
                        10.5,
                        450.0,
                        if attachment.uploading { GOLD } else { MUTED },
                    )
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate(),
                )
                .child(button(
                    &format!("attach-remove-{index}"),
                    "Remove",
                    false,
                    true,
                    move |s: &mut State| s.remove_attachment(remove_index),
                ));
            tray = tray.child(item);
        }
        panel = panel.child(tray);
    }
    if let Some(rows) = queued_rows(state) {
        panel = panel.child(rows);
    }
    panel = panel
        .child(
            col()
                .key("draft-scroll")
                .w_full()
                .max_h(93.0)
                .scroll(ScrollSpec::default())
                .child(editor),
        )
        .child({
            let left_actions = row()
                .center_y()
                .gap(if dock_width <= SMALL { 4.0 } else { 8.0 })
                .min_w(0.0)
                .child(
                    button(
                        "attach-pick",
                        "Attach",
                        false,
                        true,
                        State::pick_attachments,
                    )
                    .help(crate::i18n::localize("Pick local files to attach".into())),
                )
                .child(
                    button(
                        "attach-toggle",
                        "Path",
                        state.attach_open,
                        true,
                        State::toggle_attach,
                    )
                    .help(crate::i18n::localize(
                        "Attach a file already on the gateway host".into(),
                    )),
                )
                .child(
                    button(
                        "templates-toggle",
                        "Templates",
                        state.templates_open,
                        true,
                        State::toggle_templates,
                    )
                    .help(crate::i18n::localize("Choose a deck template".into())),
                )
                .child(
                    button(
                        "knowledge-toggle",
                        "@",
                        state.knowledge_menu_open,
                        true,
                        State::toggle_knowledge_menu,
                    )
                    .help(crate::i18n::localize(
                        "Choose the knowledge bases this conversation may search".into(),
                    )),
                )
                .child(if state.knowledge_pick.is_empty() {
                    el().size(0.0, 0.0)
                } else {
                    label(state.knowledge_pick.len().to_string(), 11.5, 600.0, GOLD)
                })
                // What the composer is doing, said with the actions on
                // the left: the web client's bar keeps its meter there
                // and gives the right of the bar to the chips that say
                // what runs the session.
                .child(if working {
                    row()
                        .center_y()
                        .gap(6.0)
                        .child(spinner(12.0, GOLD))
                        .child(note_el)
                } else if compact {
                    el().size(0.0, 0.0)
                } else {
                    note_el
                });
            if narrow || dock_width <= SMALL {
                let chips = row()
                    .center_y()
                    .gap(6.0)
                    .grow(1.0)
                    .min_w(0.0)
                    .child(permission_chip(state, true))
                    .child(model_chip(state, true))
                    .child(if let Some(chip) = context_chip(state, true) {
                        chip
                    } else {
                        el().size(0.0, 0.0)
                    });
                col()
                    .w_full()
                    .gap(8.0)
                    .px(3.0)
                    .child(left_actions.w_full().flex_wrap())
                    .child(
                        row()
                            .w_full()
                            .center_y()
                            .gap(8.0)
                            .child(chips)
                            .child(primary),
                    )
            } else {
                row()
                    .w_full()
                    .center_y()
                    .justify_between()
                    .px(3.0)
                    .gap(10.0)
                    .child(left_actions.grow(1.0))
                    .child(
                        row()
                            .center_y()
                            .gap(8.0)
                            .child(permission_chip(state, compact))
                            .child(model_chip(state, compact))
                            .child(if let Some(chip) = context_chip(state, compact) {
                                chip
                            } else {
                                el().size(0.0, 0.0)
                            })
                            .child(primary),
                    )
            }
        });
    footer.child(panel.key("composer-panel"))
}

fn export_step_names(flow: &str) -> Vec<(&'static str, &'static str)> {
    if flow == "report" {
        vec![
            ("turns", "Turns"),
            ("problem", "Problem"),
            ("decide", "Decide"),
            ("upload", "Upload"),
        ]
    } else {
        vec![("turns", "Turns"), ("export", "Export")]
    }
}

fn export_step_strip(state: &State, steps: &[(&'static str, &'static str)]) -> El {
    let current = steps
        .iter()
        .position(|(id, _)| *id == state.export_step)
        .unwrap_or(0);
    let mut strip = row().center_y().gap(8.0);
    for (index, (_, title)) in steps.iter().enumerate() {
        let active = index == current;
        let done = index < current;
        let (fill, ink) = if active {
            (GOLD, BASE)
        } else if done {
            (GREEN, BASE)
        } else {
            (PANEL, MUTED)
        };
        let mark = if done {
            "ok".to_owned()
        } else {
            (index + 1).to_string()
        };
        strip = strip.child(
            row()
                .center_y()
                .gap(6.0)
                .child(
                    el().size(22.0, 22.0)
                        .radius(CARD_R)
                        .center()
                        .fill(color(fill))
                        .child(label(mark, 10.5, 650.0, ink)),
                )
                .child(label(
                    *title,
                    12.5,
                    600.0,
                    if active { TEXT } else { MUTED },
                )),
        );
    }
    strip
}

fn export_turn_row(state: &State, turn: &TrajectoryTurn) -> El {
    let selected = state.export_selected.iter().any(|id| id == &turn.trace_id);
    let trace = turn.trace_id.clone();
    let mut line = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .px(10.0)
        .py(7.0)
        .radius(CTL_R)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .child(label(
            crate::i18n::fill("Turn {number}", &[("number", &turn.number.to_string())]),
            12.5,
            600.0,
            TEXT,
        ))
        .child(label(turn.start.as_str(), 11.5, 450.0, MUTED))
        .child(
            col().grow(1.0).min_w(0.0).child(
                label(
                    turn.input_preview.as_str(),
                    12.0,
                    450.0,
                    if selected { TEXT } else { MUTED },
                )
                .truncate(),
            ),
        );
    if turn.in_progress {
        line = line.child(label("in progress", 11.0, 500.0, GOLD));
    }
    if let Some(failure) = &turn.failure {
        line = line.child(label(
            crate::i18n::fill("failed: {failure}", &[("failure", &failure)]),
            11.0,
            500.0,
            ERROR,
        ));
    } else if let Some(stopped) = &turn.stopped_by {
        line = line.child(label(stopped.as_str(), 11.0, 500.0, MUTED));
    }
    line = line.child(label(
        if turn.in_progress {
            "running"
        } else if selected {
            "Selected"
        } else {
            "Add"
        },
        11.5,
        600.0,
        if selected { GOLD } else { MUTED },
    ));
    if !turn.in_progress {
        line = line
            .key(format!("export-turn-{}", turn.trace_id))
            .role("button")
            .label(crate::i18n::fill(
                "Turn {number}",
                &[("number", &turn.number.to_string())],
            ))
            .on_press(move |s: &mut State| s.export_toggle_turn(&trace));
    }
    line
}

fn export_turns_step(state: &State) -> El {
    let mut body = col().w_full().gap(12.0).child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(label("Flow", 12.5, 600.0, MUTED))
            .child(button(
                "export-flow-export",
                "Export package",
                state.export_flow == "export",
                !state.export_busy,
                |s: &mut State| s.set_export_flow("export"),
            ))
            .child(button(
                "export-flow-report",
                "Report a problem",
                state.export_flow == "report",
                !state.export_busy,
                |s: &mut State| s.set_export_flow("report"),
            )),
    );
    let Some(turns) = &state.export_turns else {
        let mut empty = col().w_full().gap(8.0).child(label(
            if state.export_busy {
                "Loading turns..."
            } else {
                "The turns could not be listed."
            },
            13.0,
            500.0,
            MUTED,
        ));
        if !state.export_busy {
            empty = empty.child(button(
                "export-retry-turns",
                "Retry",
                false,
                true,
                State::export_refresh_turns,
            ));
        }
        return body.child(empty);
    };
    if turns.is_empty() {
        return body.child(label(
            "This session has no turns to export yet.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    let pickable: Vec<&TrajectoryTurn> = turns.iter().filter(|turn| !turn.in_progress).collect();
    let all_selected = !pickable.is_empty()
        && pickable
            .iter()
            .all(|turn| state.export_selected.iter().any(|id| id == &turn.trace_id));
    body = body.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(button(
                "export-select-all",
                if all_selected {
                    "Clear selection"
                } else {
                    "Select all"
                },
                false,
                !state.export_busy,
                State::export_toggle_all,
            ))
            .child(label(
                crate::i18n::fill(
                    "{count} selected",
                    &[("count", &state.export_selected.len().to_string())],
                ),
                12.5,
                600.0,
                TEXT,
            )),
    );
    let mut list = col().w_full().gap(4.0);
    for turn in turns {
        list = list.child(export_turn_row(state, turn));
    }
    body.child(list)
}

fn export_package_step(state: &State) -> El {
    let mut body = col().w_full().gap(12.0).child(label(
        "Export the selected turns as a trajectory package.",
        13.0,
        450.0,
        MUTED,
    ));
    let mut name = text_input(
        &state.export_file_name,
        TextStyle::new(13.0, 450.0).lh(19.0),
    )
    .key("export-file-name")
    .label(crate::i18n::localize("File name".into()))
    .w_full()
    .h(34.0)
    .px(9.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::localize("package.tar.gz".into()), color(MUTED))
    .on_edit(|s: &mut State| &mut s.export_file_name)
    .on_submit(|s: &mut State, _| s.export_start());
    if state.export_busy {
        name = name.disabled(true);
    }
    body = body.child(
        col()
            .w_full()
            .gap(4.0)
            .child(label("File name", 12.5, 600.0, TEXT))
            .child(
                col()
                    .w_full()
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(name),
            ),
    );
    if let Some(job_id) = &state.export_job {
        let mut card = col()
            .w_full()
            .padding(12.0)
            .gap(6.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(label(
                crate::i18n::fill("Job {id}", &[("id", &job_id)]),
                12.0,
                500.0,
                MUTED,
            ));
        if let Some(status) = &state.export_job_status {
            card = card.child(
                label(
                    format!("{} | {} | {}", status.state, status.phase, status.file_name),
                    12.5,
                    600.0,
                    TEXT,
                )
                .wrap_anywhere(),
            );
            if let Some(size) = status.size_bytes {
                card = card.child(label(
                    crate::i18n::fill("{size} bytes", &[("size", &size.to_string())]),
                    12.0,
                    450.0,
                    MUTED,
                ));
            }
            if let Some(error) = &status.error {
                card = card.child(label(error.as_str(), 12.0, 500.0, ERROR).wrap_anywhere());
            }
            if let Some(url) = &status.download_url {
                let link = url.clone();
                let file_name = status.file_name.clone();
                card = card.child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(8.0)
                        .child(
                            text(url.as_str())
                                .color(color(GOLD))
                                .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
                                .wrap_anywhere()
                                .selectable(true)
                                .grow(1.0)
                                .min_w(0.0),
                        )
                        .child(button(
                            "export-download",
                            "Download",
                            true,
                            true,
                            move |s: &mut State| s.request_download(&link, &file_name),
                        )),
                );
            }
        }
        body = body.child(card);
        let active = state
            .export_job_status
            .as_ref()
            .is_none_or(|status| !matches!(status.state.as_str(), "done" | "failed" | "cancelled"));
        let mut actions = row().w_full().gap(8.0).child(button(
            "export-check",
            "Check status",
            false,
            !state.export_busy,
            State::export_check,
        ));
        if active {
            actions = actions.child(button(
                "export-cancel",
                "Cancel",
                false,
                !state.export_busy,
                State::export_cancel,
            ));
        }
        body = body.child(actions);
    }
    if let Some(notice) = &state.download_notice {
        body = body.child(label(notice.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    }
    body
}

fn export_problem_step(state: &State) -> El {
    let locked = state.export_busy;
    let mut body = col().w_full().gap(10.0).child(label(
        "Describe the problem. The selected turns are attached to the report.",
        13.0,
        450.0,
        MUTED,
    ));
    let mut description = text_input(
        &state.export_description,
        TextStyle::new(13.0, 450.0).lh(19.0),
    )
    .key("export-description")
    .label(crate::i18n::localize("Description".into()))
    .w_full()
    .min_h(64.0)
    .px(9.0)
    .py(6.0)
    .color(color(TEXT))
    .placeholder(
        crate::i18n::localize("What went wrong?".into()),
        color(MUTED),
    )
    .on_edit(|s: &mut State| &mut s.export_description);
    if locked {
        description = description.disabled(true);
    }
    body = body.child(
        col()
            .w_full()
            .gap(4.0)
            .child(label("Description", 12.5, 600.0, TEXT))
            .child(
                col()
                    .w_full()
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(description),
            ),
    );
    body = body.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(label("Severity", 12.5, 600.0, MUTED))
            .child(button(
                "export-sev-low",
                "Low",
                state.export_severity == "low",
                !locked,
                |s: &mut State| s.set_export_severity("low"),
            ))
            .child(button(
                "export-sev-medium",
                "Medium",
                state.export_severity == "medium",
                !locked,
                |s: &mut State| s.set_export_severity("medium"),
            ))
            .child(button(
                "export-sev-high",
                "High",
                state.export_severity == "high",
                !locked,
                |s: &mut State| s.set_export_severity("high"),
            ))
            .child(button(
                "export-sev-critical",
                "Critical",
                state.export_severity == "critical",
                !locked,
                |s: &mut State| s.set_export_severity("critical"),
            )),
    );
    let mut expected = text_input(&state.export_expected, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("export-expected")
        .label(crate::i18n::localize("Expected".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::localize("What did you expect?".into()),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.export_expected);
    let mut actual = text_input(&state.export_actual, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("export-actual")
        .label(crate::i18n::localize("Actual".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::localize("What happened instead?".into()),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.export_actual);
    let mut steps = text_input(&state.export_steps, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("export-steps")
        .label(crate::i18n::localize("Steps".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::localize("How can it be reproduced?".into()),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.export_steps);
    let mut reporter = text_input(&state.export_reporter, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("export-reporter")
        .label(crate::i18n::localize("Reporter".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::localize("Who is reporting?".into()),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.export_reporter)
        .on_submit(|s: &mut State, _| s.report_start());
    if locked {
        expected = expected.disabled(true);
        actual = actual.disabled(true);
        steps = steps.disabled(true);
        reporter = reporter.disabled(true);
    }
    for (title, input) in [
        ("Expected", expected),
        ("Actual", actual),
        ("Steps", steps),
        ("Reporter", reporter),
    ] {
        body = body.child(
            col()
                .w_full()
                .gap(4.0)
                .child(label(title, 12.5, 600.0, TEXT))
                .child(
                    col()
                        .w_full()
                        .radius(6.0)
                        .fill(color(PANEL))
                        .border_sides([1.0; 4], color(RULE))
                        .child(input),
                ),
        );
    }
    if !state.export_probe_done {
        if state.export_busy {
            body = body.child(label("Checking the report receiver...", 12.0, 500.0, MUTED));
        }
    } else if let Some(probe) = &state.export_probe {
        if probe.reachable {
            body = body.child(label(
                crate::i18n::fill("Report receiver: {target}", &[("target", &probe.target)]),
                12.0,
                450.0,
                MUTED,
            ));
        } else {
            body = body.child(
                col()
                    .w_full()
                    .padding(10.0)
                    .gap(6.0)
                    .radius(8.0)
                    .fill(color(WASH))
                    .border_sides([1.0; 4], color(AMBER_DP))
                    .child(label(
                        "The report receiver did not answer.",
                        12.5,
                        600.0,
                        GOLD,
                    ))
                    .child(
                        label(
                            format!("{}: {}", probe.target, probe.reason),
                            12.0,
                            450.0,
                            MUTED,
                        )
                        .wrap_anywhere(),
                    )
                    .child(button(
                        "export-probe-recheck",
                        "Check again",
                        false,
                        !state.export_busy,
                        State::report_probe,
                    )),
            );
        }
    }
    if let Some(report) = &state.export_report {
        match report.phase.as_str() {
            "collecting" => {
                body = body.child(label(
                    "Collecting and redacting the snapshot...",
                    12.5,
                    500.0,
                    MUTED,
                ));
                body = body.child(
                    row()
                        .w_full()
                        .gap(8.0)
                        .child(button(
                            "export-report-refresh",
                            "Refresh status",
                            false,
                            !state.export_busy,
                            State::report_refresh,
                        ))
                        .child(button(
                            "export-report-cancel",
                            "Cancel report",
                            false,
                            !state.export_busy,
                            State::report_cancel,
                        )),
                );
            }
            "failed" => {
                let message = report
                    .error
                    .as_ref()
                    .map(|error| error.message.clone())
                    .unwrap_or_else(|| "unknown error".into());
                body = body.child(label(
                    crate::i18n::fill("Report failed: {message}", &[("message", &message)]),
                    12.5,
                    500.0,
                    ERROR,
                ));
            }
            "cancelled" => {
                body = body.child(label("The report was cancelled.", 12.5, 500.0, MUTED));
            }
            _ => {}
        }
    }
    body
}

fn export_report_item_detail(state: &State, item: &BugReportItem) -> El {
    let mut detail = col()
        .w_full()
        .gap(6.0)
        .child(label(item.value.as_str(), 13.0, 600.0, TEXT).wrap_anywhere())
        .child(
            label(
                format!(
                    "{} | {} occurrences | {} linked",
                    item.category,
                    item.count,
                    item.linked.len()
                ),
                11.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    if item.kind == "confirmed" {
        detail = detail.child(
            label(
                "Already replaced by the redaction history. Acknowledge it to upload.",
                12.0,
                500.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
        let acknowledged = state.export_acknowledged.iter().any(|id| id == &item.id);
        let id = item.id.clone();
        detail = detail.child(button(
            &format!("report-ack-{}", item.id),
            if acknowledged {
                "Acknowledged"
            } else {
                "Acknowledge"
            },
            acknowledged,
            !state.export_busy,
            move |s: &mut State| s.report_acknowledge(&id, !acknowledged),
        ));
    } else {
        let choice = state
            .export_choices
            .get(&item.id)
            .map(String::as_str)
            .unwrap_or("kept");
        let keep_id = item.id.clone();
        let redact_id = item.id.clone();
        detail = detail.child(
            row()
                .w_full()
                .gap(6.0)
                .child(button(
                    &format!("report-keep-{}", item.id),
                    "Keep",
                    choice == "kept",
                    !state.export_busy,
                    move |s: &mut State| s.report_set_choice(&keep_id, "kept"),
                ))
                .child(button(
                    &format!("report-redact-{}", item.id),
                    "Redact",
                    choice == "redacted",
                    !state.export_busy,
                    move |s: &mut State| s.report_set_choice(&redact_id, "redacted"),
                )),
        );
    }
    if !item.masked_sample.is_empty() {
        detail = detail.child(
            label(
                crate::i18n::fill("Masked: {sample}", &[("sample", &item.masked_sample)]),
                11.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    if let Some(context) = state.export_contexts.get(&item.id) {
        for group in &context.groups {
            detail = detail.child(label(
                crate::i18n::fill(
                    "{label} | {count} occurrences",
                    &[("label", &group.label), ("count", &group.count.to_string())],
                ),
                11.5,
                600.0,
                MUTED,
            ));
            detail = detail.child(
                text(group.text.as_str())
                    .color(color(TEXT))
                    .font(TextStyle::new(11.5, 450.0).mono().lh(17.0))
                    .wrap_anywhere()
                    .selectable(true),
            );
        }
        if context.total_groups as usize > context.groups.len() {
            detail = detail.child(label(
                format!(
                    "Showing {} of {} groups.",
                    context.groups.len(),
                    context.total_groups
                ),
                11.0,
                450.0,
                MUTED,
            ));
        }
    } else {
        detail = detail.child(label("Loading contexts...", 11.5, 450.0, MUTED));
    }
    detail
}

fn export_decide_step(state: &State) -> El {
    let Some(report) = &state.export_report else {
        return label("No report is being decided.", 13.0, 500.0, MUTED);
    };
    let items = report.items.as_deref().unwrap_or(&[]);
    let mut body = col().w_full().gap(10.0);
    if let Some(history) = &report.history {
        let auto = history.auto_kept + history.auto_redacted;
        if history.state == "on" && auto > 0 {
            body = body.child(label(
                format!(
                    "Redaction history settled {auto} values automatically ({} kept, {} redacted).",
                    history.auto_kept, history.auto_redacted
                ),
                12.0,
                450.0,
                MUTED,
            ));
        } else if history.state == "off" {
            body = body.child(label("Redaction history is off.", 12.0, 450.0, MUTED));
        }
        if let Some(warning) = &history.warning {
            body = body.child(label(warning.as_str(), 12.0, 500.0, ERROR).wrap_anywhere());
        }
    }
    body = body.child(
        row()
            .w_full()
            .gap(8.0)
            .child(button(
                "report-keep-all",
                "Keep all",
                false,
                !state.export_busy,
                |s: &mut State| s.report_choice_all("kept"),
            ))
            .child(button(
                "report-redact-all",
                "Redact all",
                false,
                !state.export_busy,
                |s: &mut State| s.report_choice_all("redacted"),
            )),
    );
    if items.is_empty() {
        return body.child(label(
            "Nothing needed a decision; refresh the status to continue.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    let mut list = col()
        .w(380.0)
        .max_h(460.0)
        .gap(4.0)
        .scroll(ScrollSpec::default());
    for item in items {
        let selected = state.export_focus.as_deref() == Some(item.id.as_str());
        let id = item.id.clone();
        let choice = if item.kind == "confirmed" {
            "confirmed".to_owned()
        } else {
            state
                .export_choices
                .get(&item.id)
                .cloned()
                .unwrap_or_else(|| "kept".into())
        };
        let line = row()
            .w_full()
            .center_y()
            .gap(8.0)
            .px(8.0)
            .py(6.0)
            .radius(6.0)
            .fill(color(if selected { SELECTED } else { PANEL }))
            .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(2.0)
                    .child(label(item.value.as_str(), 12.0, 600.0, TEXT).truncate())
                    .child(
                        label(
                            format!("{} | {} | {}", item.category, item.count, choice),
                            11.0,
                            450.0,
                            MUTED,
                        )
                        .truncate(),
                    ),
            )
            .key(format!("report-item-{}", item.id))
            .role("button")
            .label(item.value.clone())
            .on_press(move |s: &mut State| s.report_focus(&id));
        list = list.child(line);
    }
    let detail = if let Some(focus_id) = &state.export_focus
        && let Some(item) = items.iter().find(|item| &item.id == focus_id)
    {
        export_report_item_detail(state, item)
    } else {
        col()
            .w_full()
            .child(label("Pick a value to review it.", 12.5, 500.0, MUTED))
    };
    body.child(
        row()
            .w_full()
            .gap(12.0)
            .child(list)
            .child(col().grow(1.0).min_w(0.0).child(detail)),
    )
}

fn export_upload_step(state: &State) -> El {
    let Some(report) = &state.export_report else {
        return label("No report is ready.", 13.0, 500.0, MUTED);
    };
    let phase = report.phase.as_str();
    let mut body = col().w_full().gap(10.0);
    if phase == "collecting" || phase == "deciding" {
        body = body.child(label(
            crate::i18n::fill(
                "Report phase: {phase}. Use Refresh status.",
                &[("phase", &phase)],
            ),
            13.0,
            500.0,
            MUTED,
        ));
    }
    if phase == "finishing" || phase == "uploading" {
        body = body.child(label(
            if phase == "uploading" {
                "Uploading the report..."
            } else {
                "Finishing the report..."
            },
            13.0,
            500.0,
            MUTED,
        ));
    }
    if let Some(summary) = &report.summary {
        let mut card = col()
            .w_full()
            .padding(12.0)
            .gap(6.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE));
        if let Some(id) = &report.bug_report_id {
            card = card.child(label(
                crate::i18n::fill("Report id: {id}", &[("id", &id)]),
                12.5,
                600.0,
                TEXT,
            ));
        }
        if let Some(size) = summary.size_bytes {
            card = card.child(label(
                crate::i18n::fill("Size: {size} bytes", &[("size", &size.to_string())]),
                12.0,
                450.0,
                MUTED,
            ));
        }
        card = card.child(label(
            crate::i18n::fill(
                "Classification: {value}",
                &[("value", &summary.classification)],
            ),
            12.0,
            450.0,
            MUTED,
        ));
        card = card.child(
            label(
                format!(
                    "Auto replaced: {} | kept: {} | redacted: {} | acknowledged: {}",
                    summary.auto_replaced, summary.kept, summary.redacted, summary.acknowledged
                ),
                12.0,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
        if !summary.completeness.is_empty() {
            card = card.child(label(
                crate::i18n::fill("Completeness: {value}", &[("value", &summary.completeness)]),
                12.0,
                450.0,
                MUTED,
            ));
        }
        for warning in &summary.warnings {
            card = card.child(label(warning.as_str(), 12.0, 500.0, GOLD).wrap_anywhere());
        }
        body = body.child(card);
    }
    if phase == "ready"
        && report
            .summary
            .as_ref()
            .is_some_and(|summary| summary.classification == "needs_review")
    {
        body = body.child(button(
            "report-risk",
            if state.export_risk {
                "Review risk accepted"
            } else {
                "Accept review risk"
            },
            state.export_risk,
            !state.export_busy,
            State::report_toggle_risk,
        ));
    }
    if phase == "uploaded"
        && let Some(receipt) = &report.receipt
    {
        body = body.child(
            label(
                crate::i18n::fill(
                    "Uploaded. Receipt: {receipt}",
                    &[("receipt", &receipt.receipt_id)],
                ),
                13.0,
                600.0,
                GREEN,
            )
            .wrap_anywhere(),
        );
        if receipt.duplicate {
            body = body.child(label(
                "This report was already uploaded; the gateway returned the existing receipt.",
                12.0,
                450.0,
                MUTED,
            ));
        }
    }
    if let Some(error) = &report.error {
        body = body.child(
            label(
                crate::i18n::fill("Upload error: {message}", &[("message", &error.message)]),
                12.5,
                500.0,
                ERROR,
            )
            .wrap_anywhere(),
        );
    }
    if let Some(dir) = &report.record_dir
        && phase != "uploaded"
    {
        body = body.child(
            label(
                crate::i18n::fill("Kept locally at {dir}", &[("dir", &dir)]),
                12.0,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    let mut actions = row().w_full().gap(8.0).child(button(
        "report-upload-check",
        "Refresh status",
        false,
        !state.export_busy,
        State::report_refresh,
    ));
    if matches!(phase, "ready" | "uploading" | "finishing") {
        actions = actions.child(button(
            "report-cancel-report",
            "Cancel report",
            false,
            !state.export_busy,
            State::report_cancel,
        ));
    }
    body = body.child(actions);
    body
}

fn export_page(state: &State) -> El {
    let steps = export_step_names(&state.export_flow);
    let mut panel = col()
        .key("export-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(12.0)
        .fill(color(PAGE));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .child(
                row()
                    .center_y()
                    .gap(18.0)
                    .child(label("Export", FS_PAGE, 600.0, TEXT))
                    .child(export_step_strip(state, &steps)),
            )
            .child(ghost_icon(
                "export-close",
                &icons::CLOSE,
                &shared_word("gui.close", "Close"),
                &shared_word("gui.close", "Close"),
                true,
                State::close_export,
            )),
    );
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let mut body = col()
        .key("export-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(12.0)
        .scroll(ScrollSpec::default());
    body = match state.export_step.as_str() {
        "export" => body.child(export_package_step(state)),
        "problem" => body.child(export_problem_step(state)),
        "decide" => body.child(export_decide_step(state)),
        "upload" => body.child(export_upload_step(state)),
        _ => body.child(export_turns_step(state)),
    };
    panel = panel.child(body.scroll_bar_styled(overlay_bar()));

    let mut footer = row().w_full().center_y().gap(8.0);
    if state.export_step == "export" || state.export_step == "problem" {
        footer = footer.child(button(
            "export-back",
            "Back",
            false,
            !state.export_busy,
            State::export_back,
        ));
    }
    let note = state.export_status.clone().unwrap_or_default();
    footer = footer.child(
        col()
            .grow(1.0)
            .min_w(0.0)
            .child(label(note, 12.5, 500.0, MUTED).truncate()),
    );
    let primary = match state.export_step.as_str() {
        "turns" => button(
            "export-next",
            "Next",
            true,
            !state.export_busy && !state.export_selected.is_empty(),
            State::export_next,
        ),
        "export" => {
            let done = state
                .export_job_status
                .as_ref()
                .is_some_and(|status| status.state == "done");
            let active = state.export_job.is_some()
                && state.export_job_status.as_ref().is_none_or(|status| {
                    !matches!(status.state.as_str(), "done" | "failed" | "cancelled")
                });
            if done {
                button(
                    "export-finish-main",
                    "Finish",
                    true,
                    true,
                    State::close_export,
                )
            } else if active {
                button(
                    "export-check-main",
                    "Check status",
                    false,
                    !state.export_busy,
                    State::export_check,
                )
            } else {
                button(
                    "export-start-main",
                    "Start export",
                    true,
                    !state.export_busy && !state.export_selected.is_empty(),
                    State::export_start,
                )
            }
        }
        "problem" => {
            if state
                .export_report
                .as_ref()
                .is_some_and(|report| report.phase == "collecting")
            {
                button(
                    "report-refresh-main",
                    "Refresh status",
                    false,
                    !state.export_busy,
                    State::report_refresh,
                )
            } else {
                button(
                    "report-start-main",
                    "Start report",
                    true,
                    !state.export_busy
                        && !state.export_description.text.trim().is_empty()
                        && !state.export_selected.is_empty(),
                    State::report_start,
                )
            }
        }
        "decide" => button(
            "report-decide-main",
            "Apply decisions",
            true,
            !state.export_busy && state.report_acknowledged_all(),
            State::report_decide,
        ),
        _ => {
            let report = state.export_report.as_ref();
            let phase = report.map(|report| report.phase.as_str()).unwrap_or("");
            let retryable = report
                .and_then(|report| report.error.as_ref())
                .is_some_and(|error| error.retryable);
            let review = report
                .and_then(|report| report.summary.as_ref())
                .is_some_and(|summary| summary.classification == "needs_review");
            match phase {
                "uploaded" => button(
                    "report-finish-main",
                    "Finish",
                    true,
                    true,
                    State::close_export,
                ),
                "upload_failed" if retryable => button(
                    "report-retry-main",
                    "Retry upload",
                    true,
                    !state.export_busy,
                    State::report_retry,
                ),
                "ready" => button(
                    "report-upload-main",
                    "Upload",
                    true,
                    !state.export_busy && (!review || state.export_risk),
                    State::report_upload,
                ),
                _ => button(
                    "report-refresh-main",
                    "Refresh status",
                    false,
                    !state.export_busy,
                    State::report_refresh,
                ),
            }
        }
    };
    panel.child(footer.child(primary))
}

fn onboard_step_mark(state: &State, index: u8) -> El {
    let (fill, ink, mark) = if state.onboard_step == index {
        (GOLD, BASE, (index + 1).to_string())
    } else if state.onboard_step > index {
        (GREEN, BASE, "ok".to_owned())
    } else {
        (PANEL, MUTED, (index + 1).to_string())
    };
    el().size(22.0, 22.0)
        .radius(CARD_R)
        .center()
        .fill(color(fill))
        .child(label(mark, 10.5, 650.0, ink))
}

fn onboard_model_step(state: &State) -> El {
    let mut body = col()
        .w_full()
        .gap(14.0)
        .child(label("Connect a model provider", 22.0, 650.0, TEXT))
        .child(label(
            "Raven needs one model provider before its first reply. Add a key, then choose a model.",
            13.0,
            450.0,
            MUTED,
        )
        .wrap_anywhere());
    let Some(options) = &state.models else {
        return body.child(label(
            if state.model_busy {
                "Loading providers..."
            } else {
                "No model catalogue is available from this gateway."
            },
            13.0,
            500.0,
            MUTED,
        ));
    };
    let current = format!(
        "{}: {} ({})",
        crate::i18n::tr("Current"),
        options.model,
        options.provider
    );
    body = body.child(label(current.as_str(), 13.0, 600.0, TEXT));
    let mut providers = col()
        .w_full()
        .max_h(240.0)
        .scroll(ScrollSpec::default())
        .gap(4.0);
    for provider in &options.providers {
        providers = providers.child(provider_row(state, provider));
    }
    body = body
        .child(label("Providers", 15.0, 600.0, MUTED))
        .child(providers);
    if let Some(slug) = &state.provider
        && let Some(provider) = options
            .providers
            .iter()
            .find(|provider| &provider.slug == slug)
    {
        body = body.child(provider_detail(state, provider));
        let from = format!("{} {}", crate::i18n::tr("Models from"), provider.name);
        body = body.child(label(from.as_str(), 15.0, 600.0, MUTED));
        let mut models = col()
            .w_full()
            .max_h(260.0)
            .scroll(ScrollSpec::default())
            .gap(4.0);
        for model in &provider.models {
            let chosen = options.model == *model && options.provider == provider.slug;
            let value = model.clone();
            let slug = provider.slug.clone();
            models = models.child(
                button(
                    &format!("onboard-model-{slug}-{model}"),
                    model,
                    chosen,
                    !state.model_busy,
                    move |s: &mut State| s.choose_model(&value, &slug),
                )
                .w_full(),
            );
        }
        if provider.models.is_empty() {
            models = models.child(label(
                "No models listed for this provider.",
                12.5,
                500.0,
                MUTED,
            ));
        }
        body = body.child(models);
    } else {
        body = body.child(label(
            "Select a provider to see its models and key form.",
            12.5,
            500.0,
            MUTED,
        ));
    }
    if !state.onboard_model_done() {
        body = body.child(label(
            "A provider with a saved key and a chosen model is required to continue.",
            12.5,
            500.0,
            ERROR,
        ));
    }
    body
}

fn onboard_search_step(state: &State) -> El {
    let vendors = [
        ("serper", "Serper"),
        ("anysearch", "AnySearch"),
        ("serpapi", "SerpApi"),
        ("tavily", "Tavily"),
        ("exa", "Exa"),
        ("brave", "Brave Search"),
        ("firecrawl", "Firecrawl"),
        ("serply", "Serply"),
        ("keenable", "Keenable"),
        ("deepseek", "DeepSeek"),
    ];
    let mut body = col()
        .w_full()
        .gap(14.0)
        .child(label("Web search", 22.0, 650.0, TEXT))
        .child(label(
            "Optional. A search vendor lets Raven look things up during a turn. You can change it later in Settings.",
            13.0,
            450.0,
            MUTED,
        )
        .wrap_anywhere());
    let mut grid = col().w_full().gap(6.0);
    for pair in vendors.chunks(2) {
        let mut line = row().w_full().gap(6.0);
        for &(id, title) in pair {
            line = line.child(
                button(
                    &format!("onboard-vendor-{id}"),
                    title,
                    state.onboard_search_vendor == id,
                    !state.onboard_busy,
                    move |s: &mut State| s.set_onboard_search_vendor(id),
                )
                .grow(1.0),
            );
        }
        if pair.len() == 1 {
            line = line.child(el().grow(1.0));
        }
        grid = grid.child(line);
    }
    body = body
        .child(label("Search vendor", 15.0, 600.0, MUTED))
        .child(grid);
    if state.onboard_search_vendor == "keenable" {
        body = body.child(label(
            "Keenable searches without a key; nothing else is needed on this step.",
            12.5,
            500.0,
            MUTED,
        ));
    } else {
        let mut key = text_input(
            &state.onboard_search_key,
            TextStyle::new(13.0, 450.0).lh(19.0),
        )
        .key("onboard-search-key")
        .label(crate::i18n::localize("Search API key".into()))
        .secure()
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::localize("Paste the vendor's API key".into()),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.onboard_search_key)
        .on_submit(|s: &mut State, _| s.save_onboard_search_key());
        if state.onboard_busy {
            key = key.disabled(true);
        }
        body = body.child(
            col()
                .w_full()
                .gap(6.0)
                .child(
                    col()
                        .w_full()
                        .radius(6.0)
                        .fill(color(PANEL))
                        .border_sides([1.0; 4], color(RULE))
                        .child(key),
                )
                .child(row().w_full().justify_end().child(button(
                    "onboard-search-save",
                    "Save key",
                    true,
                    !state.onboard_busy && !state.onboard_search_key.text.trim().is_empty(),
                    State::save_onboard_search_key,
                ))),
        );
    }
    body = body.child(label(
        if state.onboard_search_ready() {
            "A search key is on file."
        } else {
            "No key is on file yet. You can finish setup without one."
        },
        12.5,
        500.0,
        if state.onboard_search_ready() {
            MUTED
        } else {
            MUTED
        },
    ));
    body
}

fn onboard_page(state: &State) -> (El, Vec<El>) {
    let (lang_trigger, lang_layer) = onboard_lang(state);
    let mut panel = col()
        .key("onboard-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(14.0)
        .fill(color(PAGE));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .child(
                row()
                    .center_y()
                    .gap(18.0)
                    .child(
                        label("Raven", 26.0, 650.0, TEXT).font(
                            TextStyle::new(26.0, 650.0)
                                .family(rune::Family::Named(SERIF))
                                .lh(32.0),
                        ),
                    )
                    .child(
                        row()
                            .center_y()
                            .gap(8.0)
                            .child(onboard_step_mark(state, 0))
                            .child(label("Model", 13.0, 600.0, TEXT))
                            .child(onboard_step_mark(state, 1))
                            .child(label("Web search", 13.0, 600.0, TEXT)),
                    ),
            )
            .child(
                row()
                    .center_y()
                    .gap(8.0)
                    .child(lang_trigger)
                    .child(icon_button(
                        "onboard-close",
                        &icons::CLOSE,
                        "Close",
                        false,
                        true,
                        State::close_onboard,
                    )),
            ),
    );
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let mut body = col()
        .key("onboard-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(14.0)
        .scroll(ScrollSpec::default());
    body = if state.onboard_step == 0 {
        body.child(onboard_model_step(state))
    } else {
        body.child(onboard_search_step(state))
    };
    panel = panel.child(body);
    let mut footer = row().w_full().center_y().gap(8.0);
    if state.onboard_step > 0 {
        footer = footer.child(button(
            "onboard-back",
            "Back",
            false,
            !state.onboard_busy,
            State::onboard_back,
        ));
    }
    let note = state.onboard_status.clone().unwrap_or_else(|| {
        if state.onboard_step == 0 && !state.onboard_model_done() {
            "Connect a provider and choose a model to continue.".into()
        } else if state.onboard_step == 0 {
            "Ready to continue.".into()
        } else {
            "Search is optional; you can finish setup now.".into()
        }
    });
    footer = footer.child(
        col()
            .grow(1.0)
            .min_w(0.0)
            .child(label(note, 12.5, 500.0, MUTED).truncate()),
    );
    footer = if state.onboard_step == 0 {
        footer.child(button(
            "onboard-next",
            "Next",
            true,
            !state.onboard_busy && state.onboard_model_done(),
            State::onboard_next,
        ))
    } else {
        footer.child(button(
            "onboard-finish",
            "Enter Raven",
            true,
            !state.onboard_busy,
            State::finish_onboard,
        ))
    };
    (panel.child(footer), lang_layer)
}

/// The onboarding page's language: the trigger names the language in use, the
/// menu the two there are, the way the React onboarding page offers it.
fn onboard_lang(state: &State) -> (El, Vec<El>) {
    let kit = raven_kit(light_mode());
    let mut layer = Vec::new();
    let title = if state.language == "zh" {
        crate::i18n::constant("Chinese")
    } else {
        "EN".to_owned()
    };
    let trigger = row()
        .key("onboard-lang-button")
        .role("button")
        .label(crate::i18n::localize("Language".into()))
        .focusable(true)
        .h(30.0)
        .px(10.0)
        .gap(6.0)
        .radius(CTL_R)
        .hover_fill(color(WASH))
        .child(label(title.as_str(), 12.5, 600.0, TEXT))
        .child(glyph(&icons::CHEVRON_DOWN, 11.0, MUTED))
        .on_press(|s: &mut State| s.toggle_onboard_lang());
    let menu = rune_kit::Menu::new("onboard-lang")
        .label(crate::i18n::localize("Language".into()))
        .item(
            rune_kit::MenuItem::new(crate::i18n::constant("Chinese"))
                .key("onboard-lang-zh")
                .checked(state.language == "zh")
                .on_select(|s: &mut State| {
                    s.onboard_lang_open = false;
                    s.set_language("zh");
                }),
        )
        .item(
            rune_kit::MenuItem::new(crate::i18n::constant("English"))
                .key("onboard-lang-en")
                .checked(state.language == "en")
                .on_select(|s: &mut State| {
                    s.onboard_lang_open = false;
                    s.set_language("en");
                }),
        )
        .trigger(trigger)
        .open(state.onboard_lang_open)
        .on_close(|s: &mut State| s.onboard_lang_open = false);
    let trigger = menu.build(&kit, &mut layer);
    (trigger, layer)
}

fn desk_deliverable_row(file: &Deliverable) -> El {
    let title = file
        .title
        .clone()
        .filter(|title| !title.trim().is_empty())
        .unwrap_or_else(|| file.name.clone());
    let path = file.path.clone();
    let mut entry = row()
        .key(format!("desk-deliverable-{}", file.path))
        .role("button")
        .label(title.clone())
        .w_full()
        .center_y()
        .gap(8.0)
        .px(8.0)
        .py(6.0)
        .radius(6.0)
        .fill(color(BASE))
        .border_sides([1.0; 4], color(RULE))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(2.0)
                .child(label(title, 12.5, 600.0, TEXT).truncate())
                .child(
                    label(
                        format!("{}  {}", file.name, file_size(file.size)),
                        11.0,
                        450.0,
                        MUTED,
                    )
                    .truncate(),
                ),
        )
        .child(label(
            if file.missing {
                "missing".to_owned()
            } else {
                file.media_type.clone()
            },
            10.5,
            500.0,
            if file.missing { ERROR } else { MUTED },
        ));
    if !file.missing {
        entry = entry.on_press(move |s: &mut State| s.desk_open_deliverable(&path));
    }
    entry
}

fn desk_task_row(card: &TaskBoardCard) -> El {
    let session_key = card.session_key.clone();
    let group_id = card.group_id.clone();
    let title = if card.title.trim().is_empty() {
        card.group_id.clone()
    } else {
        card.title.clone()
    };
    let meta = format!(
        "{} | {} | {} events",
        card.status, card.category, card.events
    );
    row()
        .key(format!("desk-task-{}-{}", card.session_key, card.group_id))
        .role("button")
        .label(title.clone())
        .w_full()
        .center_y()
        .gap(8.0)
        .px(8.0)
        .py(6.0)
        .radius(6.0)
        .fill(color(BASE))
        .border_sides([1.0; 4], color(RULE))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(2.0)
                .child(label(title, 12.5, 600.0, TEXT).truncate())
                .child(label(meta, 11.0, 450.0, MUTED).truncate()),
        )
        .on_press(move |s: &mut State| s.desk_open_task(&session_key, &group_id))
}

fn desk_change_row(change: &DeskChange) -> El {
    let path = change.path.clone();
    let (glyph, meaning) = change_mark(change.kind.as_str());
    row()
        .key(format!("desk-change-{}", change.path))
        .role("button")
        .label(path.clone())
        .w_full()
        .center_y()
        .gap(8.0)
        .px(8.0)
        .py(6.0)
        .radius(6.0)
        .fill(color(BASE))
        .border_sides([1.0; 4], color(RULE))
        .child(label(glyph, 11.0, 650.0, GOLD).help(crate::i18n::localize(meaning.into())))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(2.0)
                .child(label(change.path.as_str(), 12.0, 500.0, TEXT).truncate())
                .child(
                    label(
                        format!("+{} -{}", change.added, change.deleted),
                        11.0,
                        450.0,
                        MUTED,
                    )
                    .truncate(),
                ),
        )
        .on_press(move |s: &mut State| s.desk_open_change(&path))
}

fn desk_palette(state: &State) -> El {
    let mut panel = col()
        .key("desk-palette")
        .absolute(state.desk_palette_x, state.desk_palette_y)
        .w(340.0)
        .h(560.0)
        .padding(12.0)
        .gap(8.0)
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(AMBER_DP));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .child(
                row()
                    .key("desk-palette-drag")
                    .grow(1.0)
                    .min_w(0.0)
                    .h(32.0)
                    .center_y()
                    .gap(6.0)
                    .hit()
                    .cursor(rune::Cursor::Grab)
                    .help(crate::i18n::localize("Drag the desk".into()))
                    .child(label("Desk", 16.0, 650.0, TEXT))
                    .on_drag(|s: &mut State, d: &mut rune::Drag, _| {
                        if d.phase == rune::Phase::Down {
                            d.set_data_xy([s.desk_palette_x, s.desk_palette_y]);
                        } else {
                            let start = d.data_xy();
                            s.desk_move_palette(start, d.dx, d.dy);
                            if d.phase == rune::Phase::Up {
                                s.desk_finish_drag();
                            }
                        }
                    }),
            )
            .child(
                row()
                    .gap(6.0)
                    .child(button(
                        "desk-refresh",
                        "Refresh",
                        false,
                        !state.desk_busy,
                        State::refresh_desk,
                    ))
                    .child(button("desk-hide", "Hide", false, true, State::close_desk)),
            ),
    );
    let mut tabs = row().w_full().gap(6.0);
    for (id, tab_label) in [
        ("deliverables", "Deliverables"),
        ("tasks", "Tasks"),
        ("changes", "Changes"),
    ] {
        let unseen = if state.desk_tab == id {
            0
        } else {
            state.desk_tab_unseen(id)
        };
        let title = if unseen > 0 {
            format!("{tab_label} ({unseen})")
        } else {
            tab_label.to_owned()
        };
        tabs = tabs.child(
            button(
                &format!("desk-tab-{id}"),
                &title,
                state.desk_tab == id,
                true,
                move |s: &mut State| s.show_desk_tab(id),
            )
            .grow(1.0),
        );
    }
    panel = panel.child(tabs);
    if state.desk_tab == "tasks" && state.board_is_updating() {
        panel = panel.child(board_updating_label());
    }
    if let Some(status) = &state.desk_status {
        panel = panel.child(label(status.as_str(), 12.0, 500.0, MUTED).wrap_anywhere());
    }
    let mut list = col()
        .key("desk-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(4.0)
        .scroll(ScrollSpec::default());
    match state.desk_tab.as_str() {
        "tasks" => match &state.boards {
            None => {
                list = list.child(label(
                    if state.desk_busy {
                        "Loading tasks..."
                    } else {
                        "No tasks loaded. Press Refresh."
                    },
                    12.0,
                    500.0,
                    MUTED,
                ));
            }
            Some(boards) if boards.cards.is_empty() => {
                list = list.child(label("No task boards yet.", 12.0, 500.0, MUTED));
            }
            Some(boards) => {
                for card in &boards.cards {
                    list = list.child(desk_task_row(card));
                }
            }
        },
        "changes" => {
            if state.desk_changes.is_empty() {
                list = list.child(label(
                    "No files changed in this session's live turns yet.",
                    12.0,
                    500.0,
                    MUTED,
                ));
            } else {
                for change in &state.desk_changes {
                    list = list.child(desk_change_row(change));
                }
            }
        }
        _ => match &state.desk_deliverables {
            None => {
                list = list.child(label(
                    if state.desk_busy {
                        "Loading deliverables..."
                    } else {
                        "No deliverables loaded. Press Refresh."
                    },
                    12.0,
                    500.0,
                    MUTED,
                ));
            }
            Some(files) if files.is_empty() => {
                list = list.child(label(
                    "Nothing delivered in this session yet.",
                    12.0,
                    500.0,
                    MUTED,
                ));
            }
            Some(files) => {
                for file in files {
                    list = list.child(desk_deliverable_row(file));
                }
            }
        },
    }
    panel.child(list.scroll_bar_styled(overlay_bar()))
}

fn desk_pane_view(state: &State, pane: &DeskPane, solo: bool) -> El {
    let id = pane.id;
    let drag_start = [pane.x, pane.y, pane.w, pane.h];
    let kind = match pane.kind {
        DeskPaneKind::File => "File",
        DeskPaneKind::Change => "Change",
        DeskPaneKind::Task => "Task",
        DeskPaneKind::Agent => "Agent",
        DeskPaneKind::Instance => "Instance",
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
        .child(label(kind, 11.0, 650.0, GOLD))
        .child(
            label(title.as_str(), 12.5, 600.0, TEXT)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    if pane.kind == DeskPaneKind::Instance {
        // What the graph it belongs to was dispatched for, and the agent
        // behind it: the pane says which work this is.
        let meta = instance
            .as_ref()
            .and_then(|row| row.run_title.clone())
            .filter(|run| !run.trim().is_empty())
            .map(|run| format!("{run} \u{b7} {}", pane.agent))
            .unwrap_or_else(|| pane.agent.clone());
        grip = grip.child(label(meta.as_str(), 11.0, 500.0, MUTED));
        if let Some(clock) = instance.as_ref().and_then(instance_turn_clock) {
            grip = grip.child(
                mono_label(clock.as_str(), 11.0, 600.0, GOLD).key(format!("desk-pane-{id}-clock")),
            );
        }
    }
    if !solo {
        grip = grip
            .hit()
            .cursor(rune::Cursor::Grab)
            .help(crate::i18n::localize("Drag to move the pane".into()))
            .on_drag(move |s: &mut State, d: &mut rune::Drag, _| {
                if d.phase == rune::Phase::Down {
                    d.set_data_rect(drag_start);
                } else {
                    let start = d.data_rect();
                    s.desk_move_pane(id, start, d.dx, d.dy);
                    if d.phase == rune::Phase::Up {
                        s.desk_finish_drag();
                    }
                }
            });
    }
    let mut head = row().w_full().center_y().gap(8.0).child(grip);
    if pane.kind == DeskPaneKind::Change {
        head = head.child(label(
            format!("+{} -{}", pane.added, pane.deleted),
            11.0,
            450.0,
            MUTED,
        ));
    }
    if pane.kind == DeskPaneKind::Change && !pane.path.is_empty() {
        let path = pane.path.clone();
        head = head.child(button_tx(
            &format!("desk-pane-{id}-copy"),
            "Copy path",
            false,
            true,
            move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&path, tx),
        ));
    }
    head = head
        .child(button(
            &format!("desk-pane-{id}-solo"),
            if solo { "Restore" } else { "Expand" },
            false,
            true,
            move |s: &mut State| s.desk_toggle_solo(id),
        ))
        .child(button(
            &format!("desk-pane-{id}-close"),
            "Close",
            false,
            true,
            move |s: &mut State| s.desk_close_pane(id),
        ));
    let mut composer: Option<El> = None;
    let body = if pane.kind == DeskPaneKind::Instance {
        let mut conversation = col().w_full().gap(6.0);
        match state.desk_instance_turns.get(&id) {
            Some(turns) if !turns.is_empty() => {
                for (index, turn) in turns.iter().enumerate() {
                    conversation = conversation.child(instance_turn_row(turn, index));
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
                        reveal_label(&state.host_platform),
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
        col()
            .w_full()
            .gap(6.0)
            .child(
                row()
                    .w_full()
                    .gap(8.0)
                    .center_y()
                    .child(
                        mono_label(path.as_str(), 11.0, 450.0, MUTED)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(if rendered {
                        caption_button(
                            &format!("desk-pane-{id}-source"),
                            if state.file_source {
                                "Show rendered"
                            } else {
                                "Show source"
                            },
                            true,
                            State::toggle_file_source,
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
                        reveal_label(&state.host_platform),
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
        .padding(12.0)
        .gap(8.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(if solo { GOLD } else { RULE }))
        .child(head)
        .child(
            col()
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .child(body),
        );
    if let Some(composer) = composer {
        card = card.child(composer);
    }
    if solo {
        card = card.absolute(0.0, 0.0).w(1248.0).h(680.0);
    } else {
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
        card = card
            .absolute(pane.x, pane.y)
            .w(pane.w)
            .h(pane.h)
            .child(resize);
    }
    card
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
    let title = crate::i18n::localize(format!("Message to {name}"));
    let placeholder = crate::i18n::localize(format!("Message {name}"));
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
            .child(label("The instance is answering.", 11.5, 500.0, GOLD))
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
        actions = actions.child(label(
            "Enter sends this message to the instance.",
            11.0,
            450.0,
            MUTED,
        ));
    }
    let ready = state
        .desk_instance_input
        .get(&pane_id)
        .is_some_and(|edit| !edit.text.trim().is_empty());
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
        .gap(6.0)
        .child(editor);
    if let Some(tray) =
        instance_attach_view(state, agent, handle, &format!("desk-instance-{pane_id}"))
    {
        composer = composer.child(tray);
    }
    composer.child(actions)
}

fn desk_panes(state: &State) -> El {
    let solo = state.desk_solo.is_some();
    let left = if solo { 16.0 } else { 610.0 };
    let width = if solo { 1248.0 } else { 640.0 };
    let mut area = col()
        .key("desk-panes")
        .absolute(left, 74.0)
        .w(width)
        .h(700.0);
    if state.desk_panes.is_empty() {
        area = area.child(
            col()
                .absolute(0.0, 0.0)
                .w(width)
                .h(100.0)
                .center()
                .radius(10.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(label(
                    "Open a deliverable, task or change from the desk.",
                    12.5,
                    500.0,
                    MUTED,
                )),
        );
    } else {
        for pane in &state.desk_panes {
            if let Some(only) = state.desk_solo
                && only != pane.id
            {
                continue;
            }
            area = area.child(desk_pane_view(
                state,
                pane,
                state.desk_solo == Some(pane.id),
            ));
        }
    }
    area
}

pub fn build(state: &State, cx: &mut Cx<State>) -> El {
    cx.labelled_buttons_keep_text();
    crate::i18n::set_language(&state.language);
    let (width, height) = cx.window_size();
    let safe_area = cx.safe_area();
    let layout = Layout::new(width, height, safe_area, cx.keyboard_inset());
    let light = crate::app::theme_is_light(state.theme, cx.system_dark());
    LIGHT.store(light, Ordering::Relaxed);
    cx.focus_ring(2.0, 1.0, color(FOCUS_WARM));
    MOTION.store(!cx.is_reduced_motion(), Ordering::Relaxed);
    let mut layer = notice_layer(state, light);
    // The upgrade stands over the page: the shade is the window's own.
    if let Some(shade) = upgrade_shade(state) {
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
        preview_window_page(state)
    } else if let Some(lightbox) = &state.lightbox {
        // The picture is over everything else, the way the web client's is.
        lightbox_preview(state, lightbox, cx)
    } else if state.export_open {
        export_page(state)
    } else if state.import_export_open {
        import_export_page(state)
    } else if state.onboard_open {
        let (page, lang) = onboard_page(state);
        layer.extend(lang);
        page
    } else if state.trajectory_open {
        trajectory_page(state, layout.width)
    } else if state.extagents_open {
        extagents_page(state)
    } else if state.knowledge_open {
        knowledge_page(state)
    } else if state.memory_open {
        memory_page(state, layout)
    } else if state.dag_open {
        dag_page(state, cx)
    } else if state.tasks_open {
        tasks_page(state, cx)
    } else if state.skill_detail_open {
        skill_detail_page(state)
    } else if state.tool_detail_open {
        tool_detail_page(state)
    } else if state.plugin_detail_open {
        plugin_detail_page(state)
    } else if state.mcp_detail_open {
        mcp_detail_page(state)
    } else if state.skills_open {
        skills_page(state, layout)
    } else {
        // The answer's own menu hangs over the window it belongs to.
        layer.extend(ctx_menu_layer(state, light));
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
        main_window(state, cx, layout)
    };
    if state.settings_open && state.upgrade_card.is_none() {
        layer.push(settings_modal(state, layout));
    }
    if state.find_open && state.upgrade_card.is_none() {
        layer.push(search_dialog(state, layout));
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
        "Conversation menu",
        false,
        state.selected.is_some(),
        State::toggle_export_menu,
    );
    rune_kit::Menu::new("conversation-menu")
        .label(crate::i18n::localize("Conversation menu".into()))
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
        .label(crate::i18n::localize("Conversation menu".into()))
        .item(
            rune_kit::MenuItem::new(crate::i18n::localize("Export".into()))
                .key("conversation-menu-export")
                .icon(&icons::DOWNLOAD)
                .on_select(|s: &mut State| s.open_export_flow("export")),
        )
        .item(
            rune_kit::MenuItem::new(crate::i18n::localize("Report a problem".into()))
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
    let caption = if state.desk_open {
        crate::i18n::localize("Hide desk".into())
    } else {
        crate::i18n::localize("Desk".into())
    };
    let name = state.desk_button_name();
    let unseen = state.desk_unread_count();
    let (bg, hover, ink) = if state.desk_open {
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
        .press_fill(color(if state.desk_open { GO_PRESS } else { SELECTED }))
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

fn view_switch(chat_active: bool) -> El {
    let chat_label = shared_word("gui.trajectory.back", "Session");
    let traj_label = shared_word("gui.trajectory.show", "Trajectory");
    let chat_btn = row()
        .key("chat-view-btn")
        .role("button")
        .label(chat_label.as_str())
        .checked(chat_active)
        .focusable(true)
        .size(28.0, 28.0)
        .center()
        .radius(8.0)
        .hover_fill(color(WASH))
        .help(chat_label)
        .child(glyph(
            &icons::BUBBLE_CHAT,
            15.0,
            if chat_active { TEXT } else { MUTED },
        ))
        .on_press(State::close_trajectory);
    let traj_btn = row()
        .key("traj-view-btn")
        .role("button")
        .label(traj_label.as_str())
        .checked(!chat_active)
        .focusable(true)
        .size(28.0, 28.0)
        .center()
        .radius(8.0)
        .hover_fill(color(WASH))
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
        .gap(2.0)
        .center_y()
        .child(chat_btn)
        .child(traj_btn)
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
            segmented_tab(
                "workspace-tab-changes",
                changes_label.as_str(),
                state.workspace_open && state.workspace_tab == "changes",
                Some(&icons::DIFF),
                |s: &mut State| {
                    s.open_workspace();
                    s.workspace_show_tab("changes");
                },
            ),
            segmented_tab(
                "workspace-tab-files",
                files_label.as_str(),
                state.workspace_open && state.workspace_tab != "changes",
                Some(&icons::FOLDER),
                |s: &mut State| {
                    s.open_workspace();
                    s.workspace_show_tab("files");
                },
            ),
            segmented_tab(
                "ws-tab-browser",
                browser_label.as_str(),
                state.browser_open,
                Some(&icons::BROWSER),
                State::open_browser,
            ),
            segmented_tab(
                "ws-tab-agents",
                agents_label.as_str(),
                state.subagents_open,
                Some(&icons::AGENTS),
                State::open_subagents,
            ),
        ],
    )
    .role("tablist")
    .grow(1.0);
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
        subagents_page(state)
    } else {
        workspace_page(state, layout)
    };
    col()
        .key("ws-pane")
        .w(width)
        .h_full()
        .gap(0.0)
        .fill(color(BASE))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(RULE))
        .child(header)
        .child(body)
}

fn main_window(state: &State, cx: &mut Cx<State>, layout: Layout) -> El {
    let narrow = layout.narrow();
    if narrow && workspace_pane_open(state) {
        return workspace_pane(state, layout);
    }
    let composer_limit = (layout.visible_height() * 0.5).max(crate::app::COMPOSER_HEIGHT);
    let title = match (&state.selected, &state.draft) {
        (Some(session), _) => session.label().to_owned(),
        (None, Some(_)) => crate::i18n::localize("New session".into()),
        (None, None) => "Raven".to_owned(),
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
    if state.renaming.is_some() {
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
    if !narrow && let Some(tag) = workdir_tag(state) {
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
    let compact_header = narrow || layout.width < 760.0;
    if !narrow && layout.width >= 820.0 && state.selected.is_some() {
        header_actions = header_actions.child(view_switch(true));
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
    header_actions = header_actions.child(conversation_menu(state));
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
    if (state.running || state.waiting_for_subagents()) && layout.keyboard <= 0.5 {
        main = main.child(live_meter(state, narrow));
    }
    main = main.child(composer(state, composer_limit, layout));
    main = main
        .pl(layout.safe_left)
        .pr(layout.safe_right)
        .pb(layout.bottom_inset());
    let mut root = row()
        .key("raven-window")
        .w_full()
        .h_full()
        .child(wash(layout));
    if !narrow && state.rail_open {
        root = root.child(rail(state, state.rail_width, layout, false));
    }
    root = root
        .child(main)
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
    }
    if state.desk_open {
        if state.desk_solo.is_none() {
            root = root.child(desk_palette(state));
        }
        root = root.child(desk_panes(state));
    }
    root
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
        crate::i18n::localize("Close".into()),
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
    for notice in &state.notices {
        region = region.toast(
            rune_kit::Toast::new(
                format!("notice-{}", notice.id),
                crate::i18n::localize(notice.text.clone()),
            )
            .build(&kit),
        );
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
        format!("{} \u{b7} {}", entry.text, detail)
    }
}

fn model_meta(label: &crate::protocol::ModelLabel) -> String {
    let mut parts = Vec::new();
    if let Some(window) = label.context_window {
        if window >= 1_000_000 {
            parts.push(crate::i18n::fill(
                "{value}M context",
                &[("value", &format!("{:.1}", window as f64 / 1_000_000.0))],
            ));
        } else if window >= 1_000 {
            parts.push(crate::i18n::fill(
                "{value}K context",
                &[("value", &(window / 1_000).to_string())],
            ));
        } else {
            parts.push(crate::i18n::fill(
                "{value} context",
                &[("value", &window.to_string())],
            ));
        }
    }
    if !label.capabilities.is_empty() {
        parts.push(label.capabilities.join(", "));
    }
    parts.join(" \u{b7} ")
}

fn model_row(state: &State, provider: &ProviderModels, model: &str) -> El {
    let chosen = match state.draft.as_ref().and_then(|draft| draft.model.as_ref()) {
        Some((staged, slug)) => staged == model && slug == &provider.slug,
        None => state
            .models
            .as_ref()
            .is_some_and(|options| options.model == model && options.provider == provider.slug),
    };
    let enabled = !state.model_busy;
    let slug = provider.slug.clone();
    let name = model.to_owned();
    let facts = provider.model_labels.get(model);
    let title = facts
        .map(|facts| facts.label.trim())
        .filter(|label| !label.is_empty())
        .unwrap_or(model);
    let mut meta_parts = Vec::new();
    if let Some(protocol) = provider
        .protocols
        .get(model)
        .filter(|protocol| !protocol.is_empty())
    {
        meta_parts.push(protocol.clone());
    }
    if let Some(facts) = facts {
        let fact_meta = model_meta(facts);
        if !fact_meta.is_empty() {
            meta_parts.push(fact_meta);
        }
    }
    let meta = meta_parts.join(" \u{b7} ");
    let has_meta = !meta.is_empty();
    let accessible = if has_meta {
        format!("{title} - {meta}")
    } else {
        title.to_owned()
    };
    let mut text_col = col().grow(1.0).min_w(0.0).gap(1.0).child(
        label(
            title,
            13.0,
            if chosen { 600.0 } else { 450.0 },
            if chosen { TEXT } else { MUTED },
        )
        .truncate()
        .help(model),
    );
    if has_meta {
        text_col = text_col.child(label(meta, 10.5, 450.0, MUTED).truncate());
    } else if title != model {
        text_col = text_col.child(label(model, 10.5, 450.0, MUTED).truncate());
    }
    let mut item = row()
        .key(format!("model-{}-{model}", provider.slug))
        .role("button")
        .label(accessible)
        .help(
            facts
                .and_then(|facts| facts.description.clone())
                .unwrap_or_default(),
        )
        .focusable(enabled)
        .disabled(!enabled)
        .h(if !has_meta && title == model {
            30.0
        } else {
            42.0
        })
        .center_y()
        .gap(8.0)
        .px(8.0)
        .w_full()
        .radius(6.0)
        .fill(if chosen {
            color(WASH)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            el().size(6.0, 6.0)
                .radius(3.0)
                .fill(color(if chosen { GOLD } else { RULE })),
        )
        .child(text_col);
    if enabled {
        item = item.on_press(move |s: &mut State| s.choose_model(&name, &slug));
    }
    item
}

fn role_badge(text: &str, dim: bool) -> El {
    row()
        .center_y()
        .h(30.0)
        .radius(15.0)
        .px(12.0)
        .gap(6.0)
        .fill(color(if dim { BASE } else { WASH }))
        .border_sides([1.0; 4], color(if dim { RULE } else { AMBER_DP }))
        .child(label(text, 12.5, 550.0, if dim { MUTED } else { TEXT }).truncate())
}

fn chat_summary(state: &State) -> String {
    let effort = chat_effort(state);
    let effort_text = if effort.is_empty() {
        "Provider default".to_owned()
    } else {
        effort_label(&effort)
    };
    let (unbounded, iters) = chat_iter_cap(state);
    let iters_text = if unbounded {
        "No cap".to_owned()
    } else {
        crate::i18n::fill("{count} times", &[("count", &iters.to_string())])
    };
    let context_text = match chat_context_pin(state) {
        Some(pin) => crate::i18n::fill("{value} tok", &[("value", &pin.to_string())]),
        None => state
            .context_window_tokens
            .map(|window| crate::i18n::fill("{value} tok", &[("value", &window.to_string())]))
            .unwrap_or_else(|| "Auto".into()),
    };
    crate::i18n::fill(
        "Effort: {effort} \u{b7} Tool calls: {iters} \u{b7} Context: {context}",
        &[
            ("effort", &effort_text),
            ("iters", &iters_text),
            ("context", &context_text),
        ],
    )
}

fn role_control(state: &State, role: &str, value: Option<&RoleValue>) -> El {
    if let Some(lock) = role_locked(state, role) {
        let text = match value {
            Some(value) => format!(
                "{} \u{b7} {}",
                value.model,
                role_provider_name(state, &value.provider)
            ),
            None => "Not set".into(),
        };
        let reason = if lock == "env" {
            "Set by exported EVEROS_* variables, which outrank anything saved here"
        } else {
            "This EverOS install is yours to manage, so Raven reads its config and does not write it"
        };
        return role_badge(&text, true).help(reason).label(format!(
            "{} - {}",
            role_name(role),
            text
        ));
    }
    if role_everos_missing(state, role) {
        let note = state
            .everos_roles
            .as_ref()
            .and_then(|roles| roles.note.clone())
            .unwrap_or_default();
        let mut badge = role_badge("The EverOS memory plugin isn't installed", true).label(
            crate::i18n::localize("The EverOS memory plugin isn't installed".into()),
        );
        if !note.is_empty() {
            badge = badge.help(note);
        }
        return badge;
    }
    let providers = role_providers(state, role);
    if providers.is_empty() && value.is_none() {
        let any_on = state.models.as_ref().is_some_and(|options| {
            options
                .providers
                .iter()
                .any(|provider| provider.authenticated)
        });
        let text = if !any_on {
            "Connect a provider first"
        } else if role_media_kind(role).is_some() {
            "Connect OpenRouter"
        } else if role_everos_section(role) == Some("rerank") {
            "No connected vendor has a rerank API EverOS can call"
        } else {
            "Connect a provider first"
        };
        let role_owned = role.to_owned();
        return button(
            &format!("role-connect-{role}"),
            text,
            false,
            !state.roles_busy,
            move |s: &mut State| s.connect_role_provider(&role_owned),
        )
        .radius(15.0)
        .h(30.0)
        .px(12.0)
        .label(text.to_owned());
    }
    let text = match value {
        Some(value) => format!(
            "{} \u{b7} {}",
            value.model,
            role_provider_name(state, &value.provider)
        ),
        None if role_follows_chat(state, role) => "Follows the chat model".into(),
        None => "Not set".into(),
    };
    let mut control = row().gap(6.0).center_y();
    if role_clearable(state, role) {
        let role_for_clear = role.to_owned();
        control = control.child(
            button(
                &format!("role-clear-{role}"),
                "\u{d7}",
                false,
                !state.roles_busy,
                move |s: &mut State| s.clear_role(&role_for_clear),
            )
            .w(28.0)
            .h(28.0)
            .px(0.0)
            .label(crate::i18n::fill(
                "Clear the {role} model",
                &[("role", &role_name(role))],
            )),
        );
    }
    let role_for_pick = role.to_owned();
    let picker = button(
        &format!("role-pill-{role}"),
        &text,
        false,
        !state.roles_busy,
        move |s: &mut State| s.open_role_picker(&role_for_pick),
    )
    .radius(15.0)
    .h(30.0)
    .px(12.0)
    .label(crate::i18n::fill(
        "Change the {role} model - {text}",
        &[("role", &role_name(role)), ("text", &text)],
    ))
    .help(text.clone());
    control.child(picker)
}

fn chat_params(state: &State) -> El {
    let effort = chat_effort(state);
    let mut effort_row = row()
        .w_full()
        .center_y()
        .gap(6.0)
        .child(label("Reasoning effort", 12.5, 600.0, TEXT).w(150.0));
    for (id, title) in [
        ("", "Provider default"),
        ("minimal", "Minimal"),
        ("low", "Low"),
        ("medium", "Medium"),
        ("high", "High"),
    ] {
        let selected = effort == id;
        let value = (!id.is_empty()).then(|| id.to_owned());
        let key = if id.is_empty() { "default" } else { id };
        effort_row = effort_row.child(button(
            &format!("chat-effort-{key}"),
            title,
            selected,
            !state.roles_busy,
            move |s: &mut State| s.set_chat_effort(value.as_deref()),
        ));
    }
    let (unbounded, iters) = chat_iter_cap(state);
    let mut iter_row = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .child(label("Tool iteration cap", 12.5, 600.0, TEXT).w(150.0));
    if unbounded {
        iter_row = iter_row
            .child(label("No cap", 12.5, 550.0, MUTED))
            .child(label(
                "Edit maxToolIterations in config.json to set a cap",
                11.5,
                450.0,
                MUTED,
            ));
    } else {
        iter_row = iter_row
            .child(button(
                "chat-iters-dec",
                "-",
                false,
                !state.roles_busy,
                |s: &mut State| s.bump_chat_iterations(-1),
            ))
            .child(label(
                crate::i18n::fill("{count} times", &[("count", &iters.to_string())]),
                12.5,
                550.0,
                TEXT,
            ))
            .child(button(
                "chat-iters-inc",
                "+",
                false,
                !state.roles_busy,
                |s: &mut State| s.bump_chat_iterations(1),
            ));
    }
    let pin = chat_context_pin(state);
    let window = state.context_window_tokens;
    let window_text = match pin {
        Some(pin) => crate::i18n::fill("Fixed at {value} tok", &[("value", &pin.to_string())]),
        None => match window {
            Some(window) => crate::i18n::fill("{value} tok", &[("value", &window.to_string())]),
            None => "Unknown for this model".into(),
        },
    };
    let context_input = text_input(
        &state.role_context_input,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("chat-context-input")
    .label(crate::i18n::localize("Fixed at".into()))
    .w(140.0)
    .h(30.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::localize("Fixed at".into()), color(MUTED))
    .disabled(state.roles_busy)
    .on_edit(|s: &mut State| &mut s.role_context_input);
    let mut context_row = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .child(label("Context window", 12.5, 600.0, TEXT).w(150.0))
        .child(label(window_text, 12.5, 550.0, MUTED))
        .child(context_input)
        .child(button(
            "chat-context-pin",
            "Fixed",
            pin.is_some(),
            !state.roles_busy,
            State::pin_chat_context,
        ));
    if pin.is_some() {
        context_row = context_row.child(button(
            "chat-context-auto",
            "Follow the model",
            false,
            !state.roles_busy,
            State::clear_chat_context_pin,
        ));
    }
    let mut panel = col()
        .key("chat-params")
        .w_full()
        .padding(12.0)
        .gap(10.0)
        .radius(8.0)
        .fill(color(BASE))
        .border_sides([1.0; 4], color(RULE))
        .child(effort_row)
        .child(iter_row)
        .child(context_row);
    if let (Some(pin), Some(window)) = (pin, window)
        && pin > window
    {
        panel = panel.child(label(
            crate::i18n::fill(
                "Above this model's {value}",
                &[("value", &window.to_string())],
            ),
            11.5,
            500.0,
            ERROR,
        ));
    }
    panel
}

fn role_row(state: &State, role: &str) -> El {
    let value = role_value(state, role);
    let mut left = col().grow(1.0).min_w(0.0).gap(2.0).child(
        row()
            .center_y()
            .gap(6.0)
            .child(label(role_name(role), 14.0, 600.0, TEXT))
            .child(if role_optional(role) {
                label("Optional", 11.0, 500.0, MUTED)
                    .px(6.0)
                    .py(1.0)
                    .radius(4.0)
                    .fill(color(BASE))
            } else {
                el()
            }),
    );
    left = left.child(label(role_use(role), 12.0, 450.0, MUTED).wrap_anywhere());
    if role == "chat" {
        let header = row().center_y().gap(8.0).child(button(
            "chat-params-toggle",
            "Parameters",
            state.chat_params_open,
            true,
            State::toggle_chat_params,
        ));
        let header = if state.chat_params_open {
            header
        } else {
            header.child(
                label(chat_summary(state), 11.5, 450.0, MUTED)
                    .grow(1.0)
                    .truncate(),
            )
        };
        left = left.child(header);
    }
    row()
        .w_full()
        .center_y()
        .justify_between()
        .gap(12.0)
        .py(6.0)
        .child(left)
        .child(role_control(state, role, value.as_ref()))
}

fn roles_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(20.0)
        .gap(14.0)
        .fill(color(PANEL));
    panel = panel.child(
        col()
            .gap(4.0)
            .child(label("Model", 15.0, 600.0, MUTED))
            .child(label(
                "Choose which model each job runs on. Unset optional roles fall back to the behavior noted beside them.",
                12.5,
                450.0,
                MUTED,
            )),
    );
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    if let Some(status) = &state.roles_status {
        panel = panel.child(label(status, 12.5, 500.0, MUTED).wrap_anywhere());
    }
    if let Some(role) = state.role_picker.as_deref() {
        panel = panel.child(role_picker(state, role));
    }
    let mut list = col()
        .key("settings-roles")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(12.0);
    let groups: [(&str, &[&str]); 3] = [
        ("Conversation and naming", &["chat", "title"]),
        (
            "Long-term memory",
            &["memllm", "embedding", "rerank", "multimodal"],
        ),
        ("Multimodal and media tools", &["image", "speech", "video"]),
    ];
    for (title, roles) in groups {
        let visible: Vec<&str> = roles
            .iter()
            .copied()
            .filter(|role| role_visible(state, role))
            .collect();
        if visible.is_empty() {
            continue;
        }
        let mut card = col()
            .w_full()
            .padding(14.0)
            .gap(4.0)
            .radius(9.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(label(title, 12.5, 650.0, GOLD));
        for role in visible {
            card = card.child(role_row(state, role));
            if role == "chat" && state.chat_params_open {
                card = card.child(chat_params(state));
            }
        }
        list = list.child(card);
    }
    panel.child(list)
}

fn role_model_row(
    state: &State,
    role: &str,
    provider: &ProviderModels,
    model: &str,
    chosen: bool,
) -> El {
    let enabled = !state.roles_busy && !state.model_busy;
    let slug = provider.slug.clone();
    let name = model.to_owned();
    let facts = provider.model_labels.get(model);
    let title = facts
        .map(|facts| facts.label.trim())
        .filter(|label| !label.is_empty())
        .unwrap_or(model);
    let mut meta_parts = Vec::new();
    if let Some(protocol) = provider
        .protocols
        .get(model)
        .filter(|protocol| !protocol.is_empty())
    {
        meta_parts.push(protocol.clone());
    }
    if let Some(facts) = facts {
        let fact_meta = model_meta(facts);
        if !fact_meta.is_empty() {
            meta_parts.push(fact_meta);
        }
    }
    let meta = meta_parts.join(" \u{b7} ");
    let has_meta = !meta.is_empty();
    let accessible = if has_meta {
        format!("{title} - {meta}")
    } else {
        title.to_owned()
    };
    let mut text_col = col().grow(1.0).min_w(0.0).gap(1.0).child(
        label(
            title,
            13.0,
            if chosen { 600.0 } else { 450.0 },
            if chosen { TEXT } else { MUTED },
        )
        .truncate()
        .help(model),
    );
    if has_meta {
        text_col = text_col.child(label(meta, 10.5, 450.0, MUTED).truncate());
    }
    let mut item = row()
        .key(format!("role-model-{role}-{}-{model}", provider.slug))
        .role("button")
        .label(accessible)
        .help(
            facts
                .and_then(|facts| facts.description.clone())
                .unwrap_or_default(),
        )
        .focusable(enabled)
        .disabled(!enabled)
        .h(if has_meta { 42.0 } else { 30.0 })
        .center_y()
        .gap(8.0)
        .px(8.0)
        .w_full()
        .radius(6.0)
        .fill(if chosen {
            color(WASH)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            el().size(6.0, 6.0)
                .radius(3.0)
                .fill(color(if chosen { GOLD } else { RULE })),
        )
        .child(text_col);
    if enabled {
        item = item.on_press(move |s: &mut State| s.pick_role(&name, &slug, false));
    }
    item
}

fn role_picker(state: &State, role: &str) -> El {
    let search = text_input(&state.role_search, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("role-search")
        .label(crate::i18n::fill(
            "Search {role} models",
            &[("role", &role_name(role))],
        ))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::fill("Search {role} models", &[("role", &role_name(role))]),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.role_search);
    let mut panel = col()
        .key("role-picker")
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(PANEL))
        .box_shadows_slice(&elevation(light_mode()))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(
            row()
                .w_full()
                .center_y()
                .justify_between()
                .child(label(
                    crate::i18n::fill("Change the {role} model", &[("role", &role_name(role))]),
                    14.0,
                    650.0,
                    TEXT,
                ))
                .child(button(
                    "role-picker-close",
                    "Close",
                    false,
                    true,
                    State::close_role_picker,
                )),
        )
        .child(search);
    let query = state.role_search.text.trim().to_lowercase();
    let raw_query = state.role_search.text.trim().to_owned();
    let kind = role_kind(role);
    let current = role_value(state, role);
    let providers = role_providers(state, role);
    if providers.is_empty() {
        let role_owned = role.to_owned();
        panel = panel
            .child(label(
                "No connected provider can serve this role yet.",
                12.5,
                500.0,
                MUTED,
            ))
            .child(button(
                "role-picker-providers",
                "Open Providers",
                false,
                true,
                move |s: &mut State| s.connect_role_provider(&role_owned),
            ));
        return panel;
    }
    let mut list = col()
        .key("role-model-list")
        .w_full()
        .max_h(280.0)
        .scroll(ScrollSpec::default())
        .gap(8.0);
    let mut any = false;
    let mut exact = false;
    for provider in &providers {
        let current_model = current
            .as_ref()
            .filter(|value| value.provider == provider.slug)
            .map(|value| value.model.as_str());
        let mut matches: Vec<String> = Vec::new();
        for model in role_offered_models(provider, kind, current_model) {
            if raw_query.is_empty() {
                matches.push(model);
                continue;
            }
            let provider_hit = provider.name.to_lowercase().contains(&query)
                || provider.slug.to_lowercase().contains(&query);
            let model_hit = model.to_lowercase().contains(&query);
            let facts_hit = provider.model_labels.get(&model).is_some_and(|facts| {
                facts.label.to_lowercase().contains(&query)
                    || facts
                        .description
                        .as_deref()
                        .unwrap_or("")
                        .to_lowercase()
                        .contains(&query)
                    || facts.kind.to_lowercase().contains(&query)
                    || facts
                        .capabilities
                        .iter()
                        .any(|cap| cap.to_lowercase().contains(&query))
            });
            if provider_hit || model_hit || facts_hit {
                if model.to_lowercase() == query
                    || model
                        .split('/')
                        .next_back()
                        .is_some_and(|short| short.eq_ignore_ascii_case(&raw_query))
                {
                    exact = true;
                }
                matches.push(model);
            }
        }
        if matches.is_empty() && !raw_query.is_empty() {
            continue;
        }
        any = true;
        let mut group = col().w_full().gap(2.0).child(
            row()
                .w_full()
                .center_y()
                .gap(6.0)
                .child(provider_mark(&provider.name, &provider.slug, 16.0))
                .child(label(
                    format!("{} ({})", provider.name, provider.slug),
                    10.5,
                    600.0,
                    MUTED,
                )),
        );
        if matches.is_empty() {
            group = group.child(label(
                crate::i18n::fill(
                    "No {kind} models added yet. Type an id above to use one.",
                    &[("kind", &kind)],
                ),
                12.0,
                450.0,
                MUTED,
            ));
        }
        for model in matches {
            let chosen = current.as_ref().is_some_and(|value| {
                value.provider == provider.slug && value.model.eq_ignore_ascii_case(&model)
            });
            group = group.child(role_model_row(state, role, provider, &model, chosen));
        }
        list = list.child(group);
    }
    if any {
        panel = panel.child(list.scroll_bar_styled(overlay_bar()));
    } else if state.model_busy {
        panel = panel.child(label("Loading models...", 12.0, 500.0, MUTED));
    } else {
        panel = panel.child(label("No matching models.", 12.0, 500.0, MUTED));
    }
    if !raw_query.is_empty() && !exact {
        let target = current
            .as_ref()
            .and_then(|value| {
                providers
                    .iter()
                    .find(|provider| provider.slug == value.provider)
                    .copied()
            })
            .or_else(|| providers.first().copied());
        if let Some(provider) = target {
            let provider_name = provider.name.clone();
            let slug = provider.slug.clone();
            let model = raw_query.clone();
            let use_label = crate::i18n::fill(
                "Use '{query}' with {provider}",
                &[("query", &raw_query), ("provider", &provider_name)],
            );
            panel = panel.child(
                row()
                    .key(format!("role-typed-{model}"))
                    .role("button")
                    .label(crate::i18n::fill(
                        "Use model {model} with {provider}",
                        &[("model", &model), ("provider", &provider_name)],
                    ))
                    .focusable(!state.roles_busy)
                    .disabled(state.roles_busy)
                    .h(34.0)
                    .center_y()
                    .w_full()
                    .px(10.0)
                    .radius(CTL_R)
                    .fill(color(WASH))
                    .hover_fill(color(SELECTED))
                    .child(label(use_label, 12.5, 550.0, GOLD).truncate())
                    .on_press(move |s: &mut State| s.pick_role(&model, &slug, true)),
            );
        }
    }
    panel
}

fn settings(state: &State) -> El {
    roles_page(state)
}

fn provider_row(state: &State, provider: &ProviderModels) -> El {
    let selected = state.provider.as_deref() == Some(provider.slug.as_str());
    let slug = provider.slug.clone();
    let mut item = row()
        .key(format!("provider-{}", provider.slug))
        .role("button")
        .label(provider.name.as_str())
        .focusable(true)
        .h(38.0)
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
        .child(provider_mark(&provider.name, &provider.slug, 20.0))
        .child(
            label(
                provider.name.as_str(),
                13.0,
                if selected { 600.0 } else { 450.0 },
                if selected { TEXT } else { MUTED },
            )
            .grow(1.0)
            .truncate(),
        )
        .child(label(
            if provider.authenticated {
                "connected"
            } else if provider.has_key {
                "key saved"
            } else {
                "no key"
            },
            11.0,
            450.0,
            MUTED,
        ));
    item = item.on_press(move |s: &mut State| s.select_provider(&slug));
    item
}

/// What the provider says it serves, and the models the reader has picked
/// from that list to put on its own list in one write.
fn provider_candidates_view(state: &State, provider: &ProviderModels) -> El {
    let mut panel = col().key("provider-candidates").w_full().gap(6.0);
    let mut head = row().w_full().center_y().gap(8.0);
    head = head
        .child(label("What this provider serves", 13.0, 600.0, MUTED).grow(1.0))
        .child(caption_button(
            "provider-models-fetch",
            "Ask the vendor",
            !state.provider_busy,
            State::fetch_provider_models,
        ));
    panel = panel.child(head);
    if state.provider_candidates_for.as_deref() != Some(provider.slug.as_str()) {
        return panel;
    }
    if !state.provider_candidates_status.is_empty() {
        panel = panel.child(
            label(
                state.provider_candidates_status.as_str(),
                11.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    if state.provider_candidates.is_empty() {
        return panel;
    }
    for candidate in &state.provider_candidates {
        panel = panel.child(provider_candidate_row(state, candidate));
    }
    let picked = state.provider_picked.len();
    if picked > 0 {
        let label = crate::i18n::fill("Add {count} models", &[("count", &picked.to_string())]);
        panel = panel.child(row().w_full().gap(8.0).child(button(
            "provider-models-add",
            label.as_str(),
            true,
            !state.provider_busy,
            State::add_picked_provider_models,
        )));
    }
    panel
}

/// One model the provider named: what it is, and whether the reader has
/// picked it for the list.
fn provider_candidate_row(state: &State, candidate: &ModelCandidate) -> El {
    let picked = state.provider_picked.contains(&candidate.id);
    let id = candidate.id.clone();
    let title = if candidate.label.is_empty() {
        candidate.id.clone()
    } else {
        candidate.label.clone()
    };
    let mut item = row()
        .key(format!("provider-candidate-{}", candidate.id))
        .role("button")
        .label(candidate.id.as_str())
        .focusable(true)
        .w_full()
        .gap(8.0)
        .px(8.0)
        .h(34.0)
        .radius(6.0)
        .fill(if picked {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            el().size(6.0, 6.0)
                .radius(3.0)
                .fill(color(if picked { GOLD } else { MUTED })),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(label(title.as_str(), 12.0, 550.0, TEXT).truncate())
                .child(label(candidate.id.as_str(), 10.5, 450.0, MUTED).truncate()),
        );
    if candidate.added {
        item = item.child(label("added", 10.0, 450.0, GREEN));
    }
    if candidate.source == "live" {
        item = item.child(label("live", 10.0, 450.0, GOLD));
    }
    item.on_press(move |s: &mut State| s.toggle_provider_candidate(&id))
}

fn provider_detail(state: &State, provider: &ProviderModels) -> El {
    let mut key = text_input(&state.provider_key, TextStyle::new(13.0, 450.0))
        .key("provider-key")
        .label(crate::i18n::localize("API key".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::localize("API key (empty keeps the stored one)".into()),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.provider_key);
    let base_placeholder = provider
        .default_api_base
        .clone()
        .filter(|base| !base.is_empty())
        .unwrap_or_else(|| crate::i18n::localize("API base (optional)".into()));
    let mut base = text_input(&state.provider_base, TextStyle::new(13.0, 450.0))
        .key("provider-base")
        .label(crate::i18n::localize("API base".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(base_placeholder, color(MUTED))
        .on_edit(|s: &mut State| &mut s.provider_base);
    if state.provider_busy {
        key = key.disabled(true);
        base = base.disabled(true);
    }
    let base_resettable = provider.default_api_base.as_deref().is_some_and(|default| {
        !default.is_empty()
            && provider
                .api_base
                .as_deref()
                .is_some_and(|base| !base.is_empty() && base != default)
    });
    let mut panel = col()
        .w_full()
        .h_full()
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .gap(10.0)
        .scroll(ScrollSpec::default())
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(provider_mark(&provider.name, &provider.slug, 34.0))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child(label(provider.name.as_str(), 18.0, 620.0, TEXT).truncate())
                        .child(label(provider.slug.as_str(), 12.0, 450.0, MUTED).truncate()),
                ),
        )
        .child(label(
            if provider.authenticated {
                "Connected"
            } else if provider.has_key {
                "Key saved, not verified"
            } else {
                "No key stored"
            },
            12.5,
            500.0,
            if provider.authenticated {
                GREEN
            } else if provider.has_key {
                GOLD
            } else {
                MUTED
            },
        ));
    if !provider.warning.trim().is_empty() {
        panel = panel.child(label(provider.warning.as_str(), 12.0, 500.0, GOLD).wrap_anywhere());
    }
    // The key the provider saved, read back on request. It belongs to this
    // provider: the one the reader left is put away with the page.
    let shown = state
        .provider_key_shown
        .as_ref()
        .filter(|(slug, _)| slug == &provider.slug)
        .map(|(_, key)| key.clone());
    if provider.accepts_api_key && provider.auth_type != "oauth" {
        panel = panel.child(key);
        if let Some(shown) = shown.as_ref() {
            panel = panel.child(
                col()
                    .key("provider-key-shown")
                    .w_full()
                    .gap(4.0)
                    .child(label(
                        crate::i18n::tr("The key this provider saved."),
                        12.0,
                        600.0,
                        MUTED,
                    ))
                    .child(
                        label(shown.as_str(), 13.0, 450.0, GOLD)
                            .font(TextStyle::new(13.0, 450.0).mono())
                            .wrap_anywhere()
                            .selectable(true),
                    ),
            );
        }
    }
    if provider.auth_type != "oauth" {
        panel = panel.child(base);
    }
    let mut actions = row().w_full().gap(8.0);
    if provider.auth_type == "oauth" {
        actions = actions.child(button(
            "provider-oauth-start",
            if provider.authenticated {
                "Re-authorize"
            } else {
                "Sign in"
            },
            true,
            !state.provider_busy,
            State::start_provider_oauth,
        ));
    } else {
        actions = actions
            .child(button(
                "provider-save",
                "Save key",
                true,
                !state.provider_busy,
                State::save_key,
            ))
            .child(button(
                "provider-check",
                "Check",
                false,
                !state.provider_busy,
                State::check_key,
            ));
    }
    if provider.accepts_api_key && provider.auth_type != "oauth" {
        if shown.is_some() {
            actions = actions.child(button(
                "provider-key-hide",
                "Hide key",
                false,
                !state.provider_busy,
                State::hide_provider_key,
            ));
        } else {
            let slug = provider.slug.clone();
            actions = actions.child(button(
                "provider-key-show",
                "Show key",
                false,
                !state.provider_busy && (provider.has_key || provider.authenticated),
                move |s: &mut State| s.reveal_provider_key(&slug),
            ));
        }
    }
    actions = actions.child(button(
        "provider-disconnect",
        "Disconnect",
        false,
        !state.provider_busy && (provider.has_key || provider.authenticated),
        State::disconnect_provider,
    ));
    if base_resettable {
        actions = actions.child(button(
            "provider-base-reset",
            "Reset base",
            false,
            !state.provider_busy,
            State::reset_provider_base,
        ));
    }
    panel = panel.child(actions);
    if provider.auth_type == "oauth"
        && let Some(oauth) = &state.provider_oauth
        && oauth.slug == provider.slug
    {
        if oauth.expired {
            panel = panel.child(
                label(
                    "The sign-in code has expired. Start sign-in again for a fresh code.",
                    12.5,
                    500.0,
                    ERROR,
                )
                .wrap_anywhere(),
            );
        } else {
            let code = format!("{} {}", crate::i18n::tr("Sign-in code"), oauth.code);
            panel = panel.child(label(code.as_str(), 14.0, 650.0, GOLD));
            panel = panel.child(
                text(oauth.uri.as_str())
                    .color(color(GOLD))
                    .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
                    .wrap_anywhere()
                    .selectable(true),
            );
            panel = panel.child(
                row()
                    .key("provider-oauth-open")
                    .role("button")
                    .label(crate::i18n::localize("Open sign-in page".into()))
                    .focusable(true)
                    .h(36.0)
                    .px(13.0)
                    .center()
                    .radius(CTL_R)
                    .fill(color(PANEL))
                    .hover_fill(color(WASH))
                    .child(label("Open sign-in page", 13.0, 600.0, TEXT))
                    .on_press(|s: &mut State, tx: &mut rune::Tx| s.open_provider_oauth_uri(tx)),
            );
        }
    }
    panel = panel.child(label("Configured models", 13.0, 600.0, MUTED));
    let mut models = row().w_full().flex_wrap().gap(6.0);
    for model in &provider.configured_models {
        let model_id = model.clone();
        models = models.child(
            row()
                .key(format!("provider-model-{model}"))
                .center_y()
                .gap(4.0)
                .px(7.0)
                .py(3.0)
                .radius(6.0)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE))
                .child(label(model.as_str(), 11.5, 450.0, TEXT))
                .child(button(
                    &format!("provider-model-remove-{model}"),
                    "Remove model",
                    false,
                    !state.provider_busy,
                    move |s: &mut State| s.remove_provider_model(&model_id),
                )),
        );
    }
    panel = panel.child(models);
    if provider.configured_models.is_empty() {
        panel = panel.child(label(
            "No models configured for this provider yet.",
            12.0,
            450.0,
            MUTED,
        ));
    }
    panel = panel.child(provider_candidates_view(state, provider));
    let mut model_input = text_input(&state.provider_model, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("provider-model-input")
        .label(crate::i18n::localize("Add model".into()))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::localize("Model id, for example google/gemini-2.5-pro".into()),
            color(MUTED),
        )
        .on_edit(|s: &mut State| &mut s.provider_model)
        .on_submit(|s: &mut State, _| s.add_provider_model());
    if state.provider_busy {
        model_input = model_input.disabled(true);
    }
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(model_input),
            )
            .child(button(
                "provider-model-add",
                "Add model",
                false,
                !state.provider_busy,
                State::add_provider_model,
            )),
    );
    panel = panel.child(label("Model display names", 13.0, 600.0, MUTED));
    let overlays = state.provider_overlays(&provider.slug);
    for overlay in &overlays {
        let model_id = overlay.model.clone();
        let mut summary = Vec::new();
        if !overlay.label.is_empty() {
            summary.push(overlay.label.clone());
        }
        if !overlay.description.is_empty() {
            summary.push(overlay.description.clone());
        }
        if !overlay.reasoning_efforts.is_empty() {
            summary.push(overlay.reasoning_efforts.join(", "));
        }
        panel = panel.child(
            row()
                .key(format!("provider-overlay-{}", overlay.model))
                .w_full()
                .center_y()
                .gap(8.0)
                .px(7.0)
                .py(4.0)
                .radius(6.0)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE))
                .child(label(overlay.model.as_str(), 11.5, 600.0, TEXT).truncate())
                .child(
                    label(summary.join(" \u{b7} "), 11.0, 450.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(button(
                    &format!("provider-overlay-clear-{}", overlay.model),
                    "Clear overlay",
                    false,
                    !state.provider_busy,
                    move |s: &mut State| s.clear_provider_overlay(&model_id),
                )),
        );
    }
    if overlays.is_empty() {
        panel = panel.child(label(
            "No custom display names for this provider yet.",
            12.0,
            450.0,
            MUTED,
        ));
    }
    let mut overlay_model = text_input(
        &state.provider_overlay_model,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("provider-overlay-model")
    .label(crate::i18n::localize("Overlay model".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::localize("Model id".into()), color(MUTED))
    .on_edit(|s: &mut State| &mut s.provider_overlay_model);
    let mut overlay_label = text_input(
        &state.provider_overlay_label,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("provider-overlay-label")
    .label(crate::i18n::localize("Display label".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::localize("Display label".into()), color(MUTED))
    .on_edit(|s: &mut State| &mut s.provider_overlay_label);
    let mut overlay_description = text_input(
        &state.provider_overlay_description,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("provider-overlay-description")
    .label(crate::i18n::localize("Description".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(
        crate::i18n::localize("One-line description".into()),
        color(MUTED),
    )
    .on_edit(|s: &mut State| &mut s.provider_overlay_description);
    let mut overlay_efforts = text_input(
        &state.provider_overlay_efforts,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("provider-overlay-efforts")
    .label(crate::i18n::localize("Reasoning efforts".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(
        crate::i18n::localize("Reasoning efforts, comma separated".into()),
        color(MUTED),
    )
    .on_edit(|s: &mut State| &mut s.provider_overlay_efforts);
    if state.provider_busy {
        overlay_model = overlay_model.disabled(true);
        overlay_label = overlay_label.disabled(true);
        overlay_description = overlay_description.disabled(true);
        overlay_efforts = overlay_efforts.disabled(true);
    }
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(overlay_model),
            )
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(overlay_label),
            ),
    );
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(overlay_description),
            )
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(overlay_efforts),
            )
            .child(button(
                "provider-overlay-save",
                "Save overlay",
                false,
                !state.provider_busy,
                State::add_provider_overlay,
            )),
    );
    panel = panel.child(label("Extra headers", 13.0, 600.0, MUTED));
    for (name, value) in &provider.extra_headers {
        let header_name = name.clone();
        panel = panel.child(
            row()
                .key(format!("provider-header-{name}"))
                .w_full()
                .center_y()
                .gap(8.0)
                .px(7.0)
                .py(4.0)
                .radius(6.0)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE))
                .child(label(name.as_str(), 11.5, 600.0, TEXT).truncate())
                .child(
                    label(value.as_str(), 11.0, 450.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(button(
                    &format!("provider-header-remove-{name}"),
                    "Remove header",
                    false,
                    !state.provider_busy,
                    move |s: &mut State| s.remove_provider_header(&header_name),
                )),
        );
    }
    let mut header_name = text_input(
        &state.provider_header_name,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("provider-header-name")
    .label(crate::i18n::localize("Header name".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::localize("Header name".into()), color(MUTED))
    .on_edit(|s: &mut State| &mut s.provider_header_name);
    let mut header_value = text_input(
        &state.provider_header_value,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("provider-header-value")
    .label(crate::i18n::localize("Header value".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::localize("Header value".into()), color(MUTED))
    .on_edit(|s: &mut State| &mut s.provider_header_value);
    if state.provider_busy {
        header_name = header_name.disabled(true);
        header_value = header_value.disabled(true);
    }
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(header_name),
            )
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(header_value),
            )
            .child(button(
                "provider-header-add",
                "Add header",
                false,
                !state.provider_busy,
                State::add_provider_header,
            )),
    );
    panel = panel.child(label("Model protocols", 13.0, 600.0, MUTED));
    for (model, protocol) in &provider.protocol_overrides {
        let model_id = model.clone();
        let effective = provider
            .protocols
            .get(model)
            .map(String::as_str)
            .unwrap_or(protocol.as_str());
        panel = panel.child(
            row()
                .key(format!("provider-protocol-{model}"))
                .w_full()
                .center_y()
                .gap(8.0)
                .px(7.0)
                .py(4.0)
                .radius(6.0)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE))
                .child(label(model.as_str(), 11.5, 450.0, TEXT).truncate())
                .child(
                    label(format!("{protocol} ({effective})"), 11.0, 500.0, GOLD)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(button(
                    &format!("provider-protocol-reset-{model}"),
                    "Auto",
                    false,
                    !state.provider_busy,
                    move |s: &mut State| {
                        s.provider_protocol_model = rune::TextEdit::new(&model_id);
                        s.set_provider_protocol("auto");
                    },
                )),
        );
    }
    let mut protocol_model = text_input(
        &state.provider_protocol_model,
        TextStyle::new(12.5, 450.0).lh(18.0),
    )
    .key("provider-protocol-model")
    .label(crate::i18n::localize("Protocol model".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::localize("Model id".into()), color(MUTED))
    .on_edit(|s: &mut State| &mut s.provider_protocol_model);
    if state.provider_busy {
        protocol_model = protocol_model.disabled(true);
    }
    let mut protocol_actions = row().center_y().gap(6.0);
    for protocol in ["auto", "chat", "responses", "anthropic"] {
        protocol_actions = protocol_actions.child(button(
            &format!("provider-protocol-{protocol}"),
            protocol,
            false,
            !state.provider_busy,
            move |s: &mut State| s.set_provider_protocol(protocol),
        ));
    }
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(protocol_model),
            )
            .child(protocol_actions),
    );
    if let Some(status) = &state.provider_status {
        panel = panel.child(label(status, 12.5, 500.0, MUTED).wrap_anywhere());
    }
    panel
}

fn providers_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-providers-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(20.0)
        .gap(14.0)
        .fill(color(PANEL));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let Some(options) = &state.models else {
        return panel
            .child(label("Providers", 15.0, 600.0, MUTED))
            .child(label(
                if state.model_busy {
                    "Loading providers..."
                } else {
                    "No provider catalogue available."
                },
                14.0,
                500.0,
                MUTED,
            ));
    };
    panel = panel.child(label("Providers", 15.0, 600.0, MUTED));
    let mut providers: Vec<&ProviderModels> = options.providers.iter().collect();
    providers.sort_by_key(|provider| (!provider.authenticated, provider.name.to_lowercase()));
    let list = col()
        .key("provider-list")
        .w(260.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .gap(3.0)
        .children(
            providers
                .into_iter()
                .map(|provider| provider_row(state, provider)),
        );
    let detail = match state.provider.as_deref().and_then(|slug| {
        options
            .providers
            .iter()
            .find(|provider| provider.slug == slug)
    }) {
        Some(provider) => provider_detail(state, provider),
        None => col()
            .grow(1.0)
            .center()
            .child(label("Select a provider", 14.0, 500.0, MUTED)),
    };
    panel.child(
        row()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(18.0)
            .child(list.scroll_bar_styled(overlay_bar()))
            .child(el().w(1.0).h_full().fill(color(RULE)))
            .child(detail),
    )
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

fn settings_nav_row(state: &State, section: &SettingsSection) -> El {
    let active = state.settings_tab == section.tab;
    let title = shared_word(section.label_key, section.label_fallback);
    let mut control = row()
        .key(section.key)
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .w_full()
        .h(34.0)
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
    if active {
        control = control
            .current(rune::Current::True)
            .border_sides([3.0, 0.0, 0.0, 0.0], color(GOLD));
    }
    let tab = section.tab;
    control.on_press(move |s: &mut State| s.show_settings_tab(tab))
}

fn settings_nav_group(state: &State, group: usize, sections: &[SettingsSection]) -> Option<El> {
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
    Some(
        col()
            .w_full()
            .gap(2.0)
            .child(group_label(group_title.as_str()).px(10.0).py(4.0))
            .children(shown.iter().map(|section| settings_nav_row(state, section))),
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
        .w_full()
        .h(32.0)
        .px(9.0)
        .gap(7.0)
        .center_y()
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(glyph(&icons::SEARCH, 14.0, FAINT))
        .child(field)
}

fn settings_nav(state: &State) -> El {
    let mut nav = col()
        .key("settings-nav")
        .w(236.0)
        .h_full()
        .gap(0.0)
        .fill(color(SNAV_BG))
        .border_sides([0.0, 1.0, 0.0, 0.0], color(RULE))
        .child(row().h(58.0).px(18.0).center_y().child(label(
            shared_word("gui.page.set", "Settings").as_str(),
            16.0,
            600.0,
            TEXT,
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
        if let Some(block) = settings_nav_group(state, group, &SETTINGS_SECTIONS) {
            items = items.child(block);
            groups += 1;
        }
    }
    if groups == 0 {
        items = items.child(
            label("No settings match", 13.0, 450.0, MUTED)
                .key("settings-nav-empty")
                .px(10.0)
                .py(4.0)
                .w_full()
                .wrap_anywhere(),
        );
    }
    nav = nav.child(items.scroll_bar_styled(overlay_bar()));
    nav
}

fn settings_content(state: &State) -> El {
    match state.settings_tab {
        SettingsTab::General => general_page(state),
        SettingsTab::Usage => usage_page(state),
        SettingsTab::Cron => cron_page(state),
        SettingsTab::Archive => archive_page(state),
        SettingsTab::Model => settings(state),
        SettingsTab::Providers => providers_page(state),
        SettingsTab::About => about_page(state),
    }
}

/// The settings dialog: a modal over the window, 1240x820 on a wide screen
/// and the whole window below the fold.
fn settings_modal(state: &State, layout: Layout) -> El {
    let full = layout.narrow() || layout.width <= SETTINGS_COMPACT;
    let width = if full {
        layout.width
    } else {
        1240.0_f32.min(layout.width * 0.92)
    };
    let height = if full {
        layout.visible_height()
    } else {
        820.0_f32.min(layout.visible_height() * 0.90)
    };
    let section = settings_section(state.settings_tab);
    let title = shared_word(section.label_key, section.label_fallback);
    let desc = shared_word(section.desc_key, section.desc_fallback);
    let close_title = shared_word("gui.close", "Close");
    let close = row()
        .key("settings-close")
        .role("button")
        .label(close_title.as_str())
        .focusable(true)
        .size(34.0, 34.0)
        .center()
        .radius(8.0)
        .hover_fill(color(WASH))
        .help(close_title)
        .child(glyph(&icons::CLOSE, 16.0, MUTED))
        .on_press(State::close_settings);
    let header = row()
        .key("settings-header")
        .w_full()
        .center_y()
        .gap(12.0)
        .px(24.0)
        .pt(15.0)
        .pb(13.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(RULE))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(3.0)
                .child(label(title.as_str(), 20.0, 600.0, TEXT).truncate())
                .child(label(desc.as_str(), 12.5, 450.0, MUTED).wrap_anywhere()),
        )
        .child(close);
    let body = col()
        .key("settings-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .child(settings_content(state))
        .scroll_bar_styled(overlay_bar());
    let main = col()
        .key("settings-main")
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .gap(0.0)
        .child(header)
        .child(body);
    let card = row()
        .key("settings-shell")
        .role("dialog")
        .label(shared_word("gui.page.set", "Settings"))
        .modal(true, State::close_settings)
        .w(width)
        .h(height)
        .radius(if full { 0.0 } else { MODAL_R })
        .clip_rounded(if full { 0.0 } else { MODAL_R })
        .fill(color(SET_PAPER))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(SET_RULE))
        .child(settings_nav(state))
        .child(main);
    el().key("settings-veil")
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .fill(color(SCRIM_DETAIL))
        .backdrop_blur(3.0)
        .center()
        .child(card)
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
}

fn theme_preview_window(light: bool) -> El {
    row()
        .grow(1.0)
        .h_full()
        .radius(5.0)
        .fill(BASE.resolve(light))
        .child(
            col()
                .w(26.0)
                .h_full()
                .padding(4.0)
                .gap(3.0)
                .fill(PANEL.resolve(light))
                .child(el().w_full().h(3.0).radius(1.5).fill(RULE.resolve(light)))
                .child(el().w(12.0).h(3.0).radius(1.5).fill(FAINT.resolve(light))),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .h_full()
                .padding(5.0)
                .gap(4.0)
                .child(el().w(22.0).h(3.0).radius(1.5).fill(FAINT.resolve(light)))
                .child(el().w_full().h(16.0).radius(3.0).fill(PANEL.resolve(light))),
        )
}

fn theme_preview(theme: Theme) -> El {
    let light = || theme_preview_window(true);
    let dark = || theme_preview_window(false);
    let mut shot = row().w_full().h(76.0).gap(2.0);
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
        .gap(26.0)
        .pt(4.0);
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
                .child(label(language_sub.as_str(), 13.0, 450.0, FAINT)),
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
                .child(label(theme_sub.as_str(), 13.0, 450.0, FAINT)),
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
    panel.child(language).child(theme)
}

fn money(value: Option<f64>) -> String {
    format!("${:.2}", value.unwrap_or(0.0))
}

fn tokens(value: Option<u64>) -> String {
    match value {
        Some(number) if number >= 1_000_000 => format!("{:.1}M", number as f64 / 1_000_000.0),
        Some(number) if number >= 1_000 => format!("{:.1}k", number as f64 / 1_000.0),
        Some(number) => number.to_string(),
        None => "-".into(),
    }
}

fn cache_hit(total: &UsageTotals) -> String {
    let cached = total.cache_read_tokens.unwrap_or(0);
    let input = total.input_tokens.unwrap_or(0);
    let all = input + cached;
    if all == 0 {
        "0.0%".into()
    } else {
        format!("{:.1}%", cached as f64 / all as f64 * 100.0)
    }
}

fn usage_tile(name: &str, value: &str) -> El {
    col()
        .w(150.0)
        .padding(10.0)
        .gap(2.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label(value, 18.0, 650.0, TEXT))
        .child(label(name, 11.5, 500.0, MUTED))
}

fn usage_header(priced: bool) -> El {
    let mut header = row()
        .w_full()
        .gap(8.0)
        .px(8.0)
        .child(label("Model", 11.0, 600.0, MUTED).w(260.0))
        .child(label("Calls", 11.0, 600.0, MUTED).w(70.0))
        .child(label("Input", 11.0, 600.0, MUTED).w(90.0))
        .child(label("Cached", 11.0, 600.0, MUTED).w(90.0))
        .child(label("Output", 11.0, 600.0, MUTED).w(90.0));
    if priced {
        header = header.child(label("Cost", 11.0, 600.0, MUTED).w(80.0));
    }
    header
}

fn usage_row(model: &UsageModel, priced: bool) -> El {
    let mut row = row()
        .w_full()
        .gap(8.0)
        .px(8.0)
        .child(
            label(model.model.as_str(), 12.5, 500.0, TEXT)
                .w(260.0)
                .truncate(),
        )
        .child(label(model.calls.to_string(), 12.5, 450.0, MUTED).w(70.0))
        .child(label(tokens(model.input_tokens), 12.5, 450.0, MUTED).w(90.0))
        .child(label(tokens(model.cache_read_tokens), 12.5, 450.0, MUTED).w(90.0))
        .child(label(tokens(model.output_tokens), 12.5, 450.0, MUTED).w(90.0));
    if priced {
        row = row.child(label(money(model.cost_usd), 12.5, 450.0, MUTED).w(80.0));
    }
    row
}

fn usage_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-usage-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(20.0)
        .gap(14.0)
        .fill(color(PANEL));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let ranges = row()
        .w_full()
        .center_y()
        .justify_between()
        .child(label("Usage", 15.0, 600.0, MUTED))
        .child(
            row()
                .gap(6.0)
                .child(button(
                    "usage-1",
                    "Today",
                    !state.usage_custom && state.usage_days == 1,
                    !state.usage_busy,
                    |s| s.set_usage_days(1),
                ))
                .child(button(
                    "usage-7",
                    "7 days",
                    !state.usage_custom && state.usage_days == 7,
                    !state.usage_busy,
                    |s| s.set_usage_days(7),
                ))
                .child(button(
                    "usage-30",
                    "30 days",
                    !state.usage_custom && state.usage_days == 30,
                    !state.usage_busy,
                    |s| s.set_usage_days(30),
                ))
                .child(button(
                    "usage-90",
                    "90 days",
                    !state.usage_custom && state.usage_days == 90,
                    !state.usage_busy,
                    |s| s.set_usage_days(90),
                ))
                .child(button(
                    "usage-custom",
                    "Custom",
                    state.usage_custom,
                    !state.usage_busy,
                    State::select_usage_custom,
                )),
        );
    panel = panel.child(ranges);
    if state.usage_custom {
        let from_input = text_input(&state.usage_from, TextStyle::new(12.5, 450.0).lh(18.0))
            .key("usage-from")
            .label(crate::i18n::localize("From date".into()))
            .w(140.0)
            .h(32.0)
            .px(8.0)
            .color(color(TEXT))
            .placeholder("YYYY-MM-DD", color(MUTED))
            .on_edit(|s: &mut State| &mut s.usage_from)
            .on_submit(|s: &mut State, _| s.apply_usage_range());
        let to_input = text_input(&state.usage_to, TextStyle::new(12.5, 450.0).lh(18.0))
            .key("usage-to")
            .label(crate::i18n::localize("To date".into()))
            .w(140.0)
            .h(32.0)
            .px(8.0)
            .color(color(TEXT))
            .placeholder("YYYY-MM-DD", color(MUTED))
            .on_edit(|s: &mut State| &mut s.usage_to)
            .on_submit(|s: &mut State, _| s.apply_usage_range());
        panel = panel.child(
            row()
                .key("usage-custom-range")
                .w_full()
                .center_y()
                .gap(8.0)
                .child(label("From date", 12.0, 500.0, MUTED))
                .child(from_input)
                .child(label("To date", 12.0, 500.0, MUTED))
                .child(to_input)
                .child(button(
                    "usage-apply",
                    "Apply",
                    true,
                    !state.usage_busy,
                    State::apply_usage_range,
                )),
        );
    }
    let Some(usage) = &state.usage else {
        return panel.child(label(
            if state.usage_busy {
                "Loading usage..."
            } else {
                "No usage loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    let total = &usage.llm.total;
    let priced = total.calls > total.cost_missing_calls;
    if total.calls == 0 && usage.tools.counts.is_empty() {
        return panel.child(
            col()
                .key("usage-empty")
                .w_full()
                .gap(4.0)
                .padding(16.0)
                .radius(8.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(label("No usage in this range.", 13.0, 500.0, MUTED))
                .child(label(
                    format!("{} to {}", usage.from, usage.to),
                    11.5,
                    450.0,
                    MUTED,
                )),
        );
    }
    let mut tiles = row()
        .w_full()
        .gap(10.0)
        .child(usage_tile("Calls", &total.calls.to_string()));
    if priced {
        tiles = tiles.child(usage_tile("Cost", &money(total.cost_usd)));
    }
    tiles = tiles
        .child(usage_tile("Output", &tokens(total.output_tokens)))
        .child(usage_tile("Cache hit", &cache_hit(total)));
    let mut content = col()
        .key("usage-content")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(12.0)
        .child(label(
            format!("{} to {}", usage.from, usage.to),
            12.0,
            450.0,
            MUTED,
        ))
        .child(tiles);
    if priced && !usage.daily.is_empty() {
        let max = usage
            .daily
            .iter()
            .filter_map(|day| day.cost_usd)
            .fold(0.01_f64, f64::max);
        let mut bars = row()
            .key("usage-bars")
            .w_full()
            .h(100.0)
            .gap(2.0)
            .items_end();
        for day in &usage.daily {
            let value = day.cost_usd.unwrap_or(0.0).max(0.0);
            let height = (value / max * 82.0).round().max(2.0) as f32;
            let ink = if value > 0.0 { GOLD } else { RULE };
            bars = bars.child(
                col().grow(1.0).min_w(0.0).h_full().justify_end().child(
                    el().key(format!("usage-bar-{}", day.date))
                        .w_full()
                        .h(height)
                        .radius(2.0)
                        .fill(color(ink))
                        .help(format!("{} \u{b7} {}", day.date, money(Some(value)))),
                ),
            );
        }
        content = content
            .child(label("Daily cost", 13.0, 600.0, MUTED))
            .child(bars);
    }
    if usage.llm.models.is_empty() {
        content = content.child(label("No usage in this range.", 13.0, 500.0, MUTED));
    } else {
        content = content.child(label("By model", 13.0, 600.0, MUTED));
        content = content.child(usage_header(priced));
        for model in &usage.llm.models {
            content = content.child(usage_row(model, priced));
        }
    }
    if !usage.tools.counts.is_empty() {
        content = content.child(label("By tool", 13.0, 600.0, MUTED));
        for tool in usage.tools.counts.iter().take(20) {
            content = content.child(
                row()
                    .w_full()
                    .gap(8.0)
                    .px(8.0)
                    .child(
                        label(tool.name.as_str(), 12.5, 500.0, TEXT)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(label(tool.count.to_string(), 12.5, 500.0, MUTED)),
            );
        }
    }
    panel.child(content)
}

#[cfg(target_arch = "wasm32")]
fn now_ms() -> u64 {
    js_sys::Date::now() as u64
}

#[cfg(not(target_arch = "wasm32"))]
fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

fn relative_time(ms: u64) -> String {
    let now = now_ms();
    if ms <= now {
        return "due".into();
    }
    let seconds = (ms - now) / 1_000;
    if seconds < 60 {
        crate::i18n::fill("in {value}s", &[("value", &seconds.to_string())])
    } else if seconds < 3_600 {
        format!("in {}m", seconds / 60)
    } else if seconds < 86_400 {
        format!("in {}h", seconds / 3_600)
    } else {
        format!("in {}d", seconds / 86_400)
    }
}

fn schedule_label(job: &CronJob) -> String {
    let words = crate::cron::schedule_words(job);
    if job.kind == "cron" && !job.tz.is_empty() {
        format!("{words} ({})", job.tz)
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
    let search = text_input(&state.cron_search, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("cron-search")
        .label(crate::i18n::tr("Search schedules"))
        .single_line()
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::tr("Search schedules"), color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_search);
    let add = row()
        .key("cron-new")
        .role("button")
        .label(crate::i18n::tr("New schedule"))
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
        .child(label(crate::i18n::tr("New schedule"), 12.5, 600.0, TEXT))
        .on_press(|s: &mut State| s.open_cron_new());
    let mut rows = col()
        .key("cron-rows")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(3.0);
    if on.is_empty() && off.is_empty() {
        rows = rows.child(
            label(
                if jobs.is_empty() {
                    "No scheduled jobs."
                } else {
                    "No schedule matches."
                },
                12.0,
                450.0,
                MUTED,
            )
            .key("cron-empty"),
        );
    }
    if !on.is_empty() {
        rows = rows.child(label("On", 11.0, 600.0, MUTED).key("cron-group-on"));
        rows = rows.children(on.iter().copied().map(|job| cron_row(state, job)));
    }
    if !off.is_empty() {
        rows = rows.child(label("Off", 11.0, 600.0, MUTED).key("cron-group-off"));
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
        let failed = crate::i18n::localize("Failed".into());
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
            &job.name,
            !state.cron_busy,
            move |s: &mut State| s.toggle_cron_id(&switch_id),
        ));
    item = item.on_press(move |s: &mut State| s.select_cron(&id));
    item
}

/// The editor: the name, the frequency, and what the job says when it fires.
fn cron_form(state: &State, edit: &CronEdit) -> El {
    let field = |key: &'static str, title: &'static str, input: El| {
        col()
            .key(key)
            .gap(3.0)
            .child(label(title, 11.0, 500.0, MUTED))
            .child(input)
    };
    let name = text_input(&state.cron_name, TextStyle::new(12.5, 450.0))
        .key("cron-name")
        .label(crate::i18n::tr("Name"))
        .single_line()
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::tr("Name"), color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_name)
        .on_submit(|s: &mut State, _| s.save_cron());
    let message = text_input(&state.cron_message, TextStyle::new(12.5, 450.0).lh(18.0))
        .key("cron-message")
        .label(crate::i18n::tr("Instruction"))
        .w_full()
        .h(72.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            crate::i18n::tr("What to send Raven when it fires"),
            color(MUTED),
        )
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
        .label(crate::i18n::tr("Once"))
        .single_line()
        .w(200.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("2026-12-24T09:30", color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_at_local);
    let expr = text_input(&state.cron_expr, TextStyle::new(12.5, 450.0))
        .key("cron-expr")
        .label(crate::i18n::tr("Expression"))
        .single_line()
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("0 8 * * *", color(MUTED))
        .on_edit(|s: &mut State| &mut s.cron_expr);
    let hours: Vec<(String, u64)> = vec![
        (crate::i18n::tr("Hourly"), 3_600_000),
        (crate::i18n::fill("every {n} h", &[("n", "2")]), 7_200_000),
        (crate::i18n::fill("every {n} h", &[("n", "3")]), 10_800_000),
        (crate::i18n::fill("every {n} h", &[("n", "4")]), 14_400_000),
        (crate::i18n::fill("every {n} h", &[("n", "6")]), 21_600_000),
        (crate::i18n::fill("every {n} h", &[("n", "12")]), 43_200_000),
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
            "Daily",
            edit.freq == Freq::Day,
            |s: &mut State| s.set_cron_freq(Freq::Day),
        ))
        .child(cron_chip(
            "cron-freq-week",
            "Weekly",
            edit.freq == Freq::Week,
            |s: &mut State| s.set_cron_freq(Freq::Week),
        ))
        .child(cron_chip(
            "cron-freq-month",
            "Monthly",
            edit.freq == Freq::Month,
            |s: &mut State| s.set_cron_freq(Freq::Month),
        ))
        .child(cron_chip(
            "cron-freq-once",
            "Once",
            edit.freq == Freq::Once,
            |s: &mut State| s.set_cron_freq(Freq::Once),
        ))
        .child(cron_chip(
            "cron-freq-cron",
            "Custom",
            edit.freq == Freq::Cron,
            |s: &mut State| s.set_cron_freq(Freq::Cron),
        ));
    let mut controls = col().key("cron-controls").w_full().gap(8.0);
    match edit.freq {
        Freq::Hour => {}
        Freq::Day => controls = controls.child(field("cron-field-time", "Time", clock)),
        Freq::Week => {
            let mut days = row().key("cron-weekdays").w_full().gap(6.0);
            for (index, name) in ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
                .iter()
                .enumerate()
            {
                let wd = index as u32;
                let key = format!("cron-dow-{index}");
                days = days.child(cron_chip(
                    &key,
                    name,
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
    col()
        .key("cron-form")
        .w_full()
        .gap(10.0)
        .child(field("cron-field-name", "Name", name))
        .child(field(
            "cron-field-frequency",
            "Frequency",
            col().gap(6.0).child(hourly).child(hourly_more).child(freq),
        ))
        .child(controls)
        .child(field("cron-field-instruction", "Instruction", message))
}

/// What the job has done, as far as the gateway remembers.
fn cron_runs(state: &State, job: &CronJob) -> El {
    let mut section = col().key("cron-runs").w_full().gap(6.0);
    section = section.child(label("Recent runs", 12.0, 600.0, MUTED).key("cron-runs-title"));
    if state.cron_runs_id.as_deref() != Some(job.id.as_str()) {
        section = section.child(
            label(
                if state.cron_runs_busy {
                    "Reading runs..."
                } else {
                    "Never run."
                },
                12.0,
                450.0,
                MUTED,
            )
            .key("cron-runs-empty"),
        );
        return section;
    }
    if state.cron_runs.is_empty() {
        section = section.child(label("Never run.", 12.0, 450.0, MUTED).key("cron-runs-empty"));
        return section;
    }
    for (index, run) in state.cron_runs.iter().enumerate() {
        let at = crate::cron::instant_words(run.at_ms);
        let note = if run.preview.is_empty() {
            if run.ok {
                crate::i18n::tr("Done")
            } else {
                crate::i18n::tr("Failed")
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
        None => crate::i18n::tr("New schedule"),
    };
    panel = panel.child(label(title.as_str(), 18.0, 620.0, TEXT).key("cron-detail-name"));
    if let Some(job) = job {
        panel = panel.child(
            label(schedule_label(job).as_str(), 13.0, 500.0, MUTED).key("cron-detail-schedule"),
        );
        if let Some(next) = job.next_run_at_ms {
            panel = panel.child(
                label(
                    crate::i18n::fill("Next run {value}", &[("value", &relative_time(next))])
                        .as_str(),
                    12.0,
                    450.0,
                    MUTED,
                )
                .key("cron-detail-next"),
            );
        }
        if let Some(status) = &job.last_status {
            let ink = if status == "ok" {
                GREEN
            } else if status == "error" {
                ERROR
            } else {
                MUTED
            };
            panel = panel.child(
                label(
                    crate::i18n::fill("Last run: {value}", &[("value", status)]).as_str(),
                    12.0,
                    500.0,
                    ink,
                )
                .key("cron-detail-status"),
            );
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
                if creating { "Create" } else { "Save" },
                true,
                !state.cron_busy,
                State::save_cron,
            ))
            .child(button(
                "cron-cancel",
                "Cancel",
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
                    "Run now",
                    false,
                    !state.cron_busy,
                    State::run_cron,
                ))
                .child(button(
                    "cron-session",
                    "Open its session",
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
                    "Delete",
                    false,
                    !state.cron_busy,
                    State::ask_delete_cron,
                )),
        );
    }
    if state.cron_confirm {
        panel = panel.child(
            col()
                .key("cron-delete-panel")
                .w_full()
                .padding(8.0)
                .gap(6.0)
                .radius(CTL_R)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(label("Delete this job?", 12.0, 600.0, TEXT))
                .child(
                    row()
                        .w_full()
                        .gap(6.0)
                        .child(
                            button(
                                "cron-delete-cancel",
                                "Cancel",
                                false,
                                true,
                                State::cancel_delete_cron,
                            )
                            .grow(1.0),
                        )
                        .child(
                            button(
                                "cron-delete-confirm",
                                "Delete",
                                false,
                                !state.cron_busy,
                                State::confirm_delete_cron,
                            )
                            .grow(1.0),
                        ),
                ),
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
    panel = panel.child(label("Cron", 15.0, 600.0, MUTED));
    let Some(jobs) = &state.cron else {
        return panel.child(label(
            if state.cron_busy {
                "Loading jobs..."
            } else {
                "No jobs loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    let list = cron_side(state, jobs);
    let detail = match state.cron_edit.as_ref() {
        Some(edit) => {
            let job = edit
                .id
                .as_deref()
                .and_then(|id| jobs.iter().find(|job| job.id.as_str() == id));
            cron_editor(state, edit, job)
        }
        None => col()
            .grow(1.0)
            .center()
            .child(label("Select a job", 14.0, 500.0, MUTED)),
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
    panel = panel.child(label("Archive", 15.0, 600.0, MUTED));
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
            list = list.child(label(
                if state.archive_busy {
                    "Loading archived sessions..."
                } else {
                    "No archived sessions loaded."
                },
                14.0,
                500.0,
                MUTED,
            ));
        }
        Some(sessions) if sessions.is_empty() => {
            list = list.child(label("No archived sessions yet", 13.0, 500.0, MUTED));
        }
        Some(sessions) => {
            for session in sessions {
                let id = session.id.clone();
                let restore = id.clone();
                let delete = id.clone();
                let when = crate::clock::when_label(session.updated_at, &now);
                let detail = if when.is_empty() {
                    session.id.clone()
                } else {
                    when
                };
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
                            col()
                                .grow(1.0)
                                .min_w(0.0)
                                .gap(2.0)
                                .child(label(session.label(), 13.0, 550.0, TEXT).truncate())
                                .child(label(detail.as_str(), 11.0, 450.0, MUTED).truncate()),
                        )
                        .child(button(
                            &format!("archive-restore-{id}"),
                            "Restore",
                            false,
                            !state.archive_busy,
                            move |s: &mut State| s.restore_session(&restore),
                        ))
                        .child(button(
                            &format!("archive-delete-{id}"),
                            "Delete",
                            false,
                            !state.archive_busy,
                            move |s: &mut State| s.ask_delete_archive(&delete),
                        )),
                );
            }
        }
    }
    panel = panel.child(list.scroll_bar_styled(overlay_bar()));
    if let Some(id) = &state.archive_confirm {
        panel = panel.child(
            col()
                .w_full()
                .padding(10.0)
                .gap(6.0)
                .radius(8.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    label(
                        crate::i18n::fill("Delete {id}?", &[("id", &id)]),
                        12.0,
                        600.0,
                        TEXT,
                    )
                    .wrap_anywhere(),
                )
                .child(
                    row()
                        .w_full()
                        .gap(6.0)
                        .child(
                            button(
                                "archive-cancel",
                                "Cancel",
                                false,
                                true,
                                State::cancel_delete_archive,
                            )
                            .grow(1.0),
                        )
                        .child(
                            button(
                                "archive-confirm",
                                "Delete",
                                false,
                                !state.archive_busy,
                                State::confirm_delete_archive,
                            )
                            .grow(1.0),
                        ),
                ),
        );
    }
    let auto_on = crate::app::auto_archive_on(&state.settings_raw);
    let switch_label = crate::i18n::tr("Auto-archive");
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
                    .child(label("Auto-archive", 13.0, 600.0, TEXT))
                    .child(label(
                        crate::i18n::fill(
                            "Sessions with no new message for {n} days",
                            &[("n", "30")],
                        ),
                        11.5,
                        450.0,
                        MUTED,
                    )),
            )
            .child(switch_control(
                "archive-auto-switch",
                auto_on,
                &switch_label,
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

fn channel_field_label(row: &ChannelRow, key: &str) -> String {
    row.fields
        .iter()
        .find(|field| field.key == key)
        .map(|field| field.label.clone())
        .filter(|label| !label.is_empty())
        .unwrap_or_else(|| key.to_owned())
}

/// The lamp beside a channel's name: green while it receives, red when the
/// host tried it and could not start it, dim while it is still to get in.
fn channel_status_dot(shown: ChannelShown) -> El {
    let ink = match shown {
        ChannelShown::Live => GREEN,
        ChannelShown::Broken => ERROR,
        ChannelShown::Idle => RULE,
    };
    el().size(7.0, 7.0).radius(2.0).fill(color(ink))
}

/// The three views the connections page offers, each with how many
/// entrances it holds.
fn channel_tab_row(state: &State) -> El {
    let counts = state.channel_counts();
    row()
        .key("channel-tabs")
        .w_full()
        .gap(8.0)
        .child(channel_tab_chip(
            "channel-tab-all",
            "All",
            counts.all,
            state.channel_tab == ChannelTab::All,
            |s: &mut State| s.set_channel_tab(ChannelTab::All),
        ))
        .child(channel_tab_chip(
            "channel-tab-on",
            "Connected",
            counts.on,
            state.channel_tab == ChannelTab::On,
            |s: &mut State| s.set_channel_tab(ChannelTab::On),
        ))
        .child(channel_tab_chip(
            "channel-tab-off",
            "Not connected",
            counts.off,
            state.channel_tab == ChannelTab::Off,
            |s: &mut State| s.set_channel_tab(ChannelTab::Off),
        ))
}

fn channel_tab_chip(
    key: &str,
    title: &str,
    count: usize,
    selected: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .h(28.0)
        .px(12.0)
        .gap(6.0)
        .center()
        .radius(14.0)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .child(label(
            title.as_str(),
            11.5,
            600.0,
            if selected { TEXT } else { MUTED },
        ))
        .child(mono_label(count.to_string(), 11.0, 500.0, MUTED))
        .on_press(action)
}

fn connections_page(state: &State) -> El {
    let mut panel = col()
        .key("connections-page")
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .gap(12.0);
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    panel = panel.child(
        row()
            .key("connections-bar")
            .w_full()
            .center_y()
            .justify_end()
            .child(button(
                "channels-refresh",
                "Refresh",
                false,
                !state.channels_busy,
                State::refresh_channels,
            )),
    );
    panel = panel.child(channel_tab_row(state));
    // Nothing running that could host an entrance: every one of them is deaf
    // for the same reason, so it is said once, here, and no row repeats it.
    if state.channels.is_some() && !state.channels_gateway {
        panel = panel.child(label(
            "No channel host is running. A connect or disconnect is saved and applies when one starts.",
            12.5,
            500.0,
            MUTED,
        )
        .wrap_anywhere());
    }
    if let Some(name) = state.channel_qr_name.clone()
        && let Some(row) = state
            .channels
            .as_ref()
            .and_then(|rows| rows.iter().find(|row| row.name == name))
    {
        panel = panel.child(channel_qr_panel(state, row));
    }

    if let Some((name, edits)) = &state.channel_form {
        panel = panel.child(label(
            crate::i18n::fill("Configure {name}", &[("name", &channel_label(name))]),
            14.0,
            600.0,
            TEXT,
        ));
        let entry = state
            .channels
            .as_ref()
            .and_then(|rows| rows.iter().find(|row| &row.name == name));
        if let Some(entry) = entry
            && !entry.missing.is_empty()
        {
            let labels: Vec<String> = entry
                .missing
                .iter()
                .map(|key| channel_field_label(entry, key))
                .collect();
            panel = panel.child(
                label(
                    crate::i18n::fill("Missing: {labels}", &[("labels", &labels.join(", "))]),
                    12.0,
                    500.0,
                    ERROR,
                )
                .wrap_anywhere(),
            );
        }
        let mut form = col()
            .w_full()
            .max_h(430.0)
            .scroll(ScrollSpec::default())
            .padding(14.0)
            .gap(8.0)
            .radius(10.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(GOLD));
        let live = entry
            .is_some_and(|row| channel_shown(row, state.channels_gateway) == ChannelShown::Live);
        if !live && let Some(guide) = channel_guide_row(name) {
            form = form.child(guide);
        }
        for (group, fields) in channel_edit_groups(name, edits) {
            if let Some((prefix, group)) = group {
                form = form.child(
                    row()
                        .key(format!("channel-group-{}", prefix.trim_end_matches('_')))
                        .child(label(group, 11.0, 600.0, GOLD)),
                );
            }
            for edit in fields {
                form = form.child(channel_edit_field(edit));
            }
        }
        form = form.child(
            row()
                .w_full()
                .gap(8.0)
                .child(button(
                    "channel-save",
                    "Save and connect",
                    true,
                    !state.channels_busy,
                    State::save_channel,
                ))
                .child(button(
                    "channel-cancel",
                    "Cancel",
                    false,
                    true,
                    State::close_channel_form,
                )),
        );
        panel = panel.child(form);
    }
    if let Some(status) = &state.channels_status {
        panel = panel.child(
            label(&crate::i18n::localize(status.clone()), 12.5, 500.0, MUTED).wrap_anywhere(),
        );
    }

    if state.channels.is_none() {
        return panel.child(label(
            if state.channels_busy {
                "Loading channels..."
            } else {
                "Channels have not been loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    }
    let visible = state.visible_channels();
    if visible.is_empty() {
        let empty = match state.channel_tab {
            ChannelTab::All => "No channels available yet",
            ChannelTab::On => "No channel connected yet",
            ChannelTab::Off => "Every channel is connected",
        };
        return panel.child(label(empty, 13.0, 500.0, MUTED));
    }
    let mut list = col()
        .key("channels-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(6.0)
        .scroll(ScrollSpec::default());
    for channel in visible {
        let name = channel.name.clone();
        let connect_name = name.clone();
        let edit_name = name.clone();
        let shown = channel_shown(channel, state.channels_gateway);
        let mut entry = row()
            .w_full()
            .center_y()
            .gap(10.0)
            .px(10.0)
            .py(8.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(2.0)
                    .child(
                        row()
                            .gap(6.0)
                            .center_y()
                            .child(channel_status_dot(shown))
                            .child(label(channel_label(&name), 13.0, 600.0, TEXT)),
                    )
                    .child(label(
                        channel_line(channel, state.channels_gateway),
                        11.5,
                        450.0,
                        MUTED,
                    ))
                    .child(label(
                        channel_foot(channel, state.channels_gateway),
                        10.5,
                        600.0,
                        match shown {
                            ChannelShown::Live => GREEN,
                            ChannelShown::Broken => ERROR,
                            ChannelShown::Idle => MUTED,
                        },
                    )),
            );
        if channel_scan_login(channel) {
            entry = entry.child(button(
                &format!("channel-signin-{name}"),
                "Sign in",
                true,
                !state.channels_busy,
                move |s: &mut State| s.open_channel_qr(&connect_name),
            ));
        } else if channel.enabled {
            entry = entry.child(button(
                &format!("channel-toggle-{name}"),
                "Disconnect",
                false,
                !state.channels_busy,
                move |s: &mut State| s.toggle_channel(&connect_name),
            ));
        } else if channel.missing.is_empty() {
            entry = entry.child(button(
                &format!("channel-toggle-{name}"),
                "Connect",
                true,
                !state.channels_busy,
                move |s: &mut State| s.toggle_channel(&connect_name),
            ));
        } else {
            entry = entry.child(button(
                &format!("channel-configure-{name}"),
                "Configure",
                false,
                !state.channels_busy,
                move |s: &mut State| s.open_channel_form(&connect_name),
            ));
        }
        if !channel.fields.is_empty() && (channel.enabled || channel.missing.is_empty()) {
            entry = entry.child(button(
                &format!("channel-edit-{name}"),
                "Edit",
                false,
                !state.channels_busy,
                move |s: &mut State| s.open_channel_form(&edit_name),
            ));
        }
        list = list.child(entry);
    }
    panel.child(list.scroll_bar_styled(overlay_bar()))
}

fn browser_tab_row(state: &State, tab: &BrowserTab, total: usize) -> El {
    let index = tab.index;
    let activate_index = index;
    let close_index = index;
    let title = if tab.title.trim().is_empty() {
        tab.url.as_str()
    } else {
        tab.title.as_str()
    };
    let mut entry = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .px(8.0)
        .py(5.0)
        .radius(6.0)
        .fill(color(if tab.active { SELECTED } else { PANEL }))
        .child(
            label(format!("{title}  {}", tab.url), 11.5, 450.0, MUTED)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    if tab.loading == Some(true) {
        entry = entry.child(label("loading", 11.0, 450.0, GOLD));
    }
    if !tab.active {
        entry = entry.child(button(
            &format!("browser-tab-{index}-activate"),
            "Activate",
            false,
            !state.browser_busy,
            move |s: &mut State| s.browser_activate_tab(activate_index),
        ));
    }
    if total > 1 {
        entry = entry.child(button(
            &format!("browser-tab-{index}-close"),
            "Close",
            false,
            !state.browser_busy,
            move |s: &mut State| s.browser_close_tab(close_index),
        ));
    }
    entry
}

fn browser_ref_row(state: &State, entry: &BrowserRef) -> El {
    let reference = entry.reference.clone();
    let mut title = format!("{} {}", entry.role, entry.name);
    if let Some(value) = &entry.value {
        title.push_str(&format!(" = {value}"));
    }
    if let Some(href) = &entry.href {
        title.push_str(&format!(" -> {href}"));
    }
    let title: String = title.chars().take(120).collect();
    button(
        &format!("browser-ref-{}", entry.reference),
        &title,
        false,
        !state.browser_busy && entry.disabled != Some(true),
        move |s: &mut State| s.browser_click(&reference),
    )
    .w_full()
}

/// The pages the session looked at, the way the web client lists them.
fn session_pages(state: &State) -> El {
    let mut list = col().key("browser-pages").w_full().gap(2.0);
    list = list.child(label("Pages this session looked at", 12.5, 650.0, TEXT));
    for page in &state.session_pages {
        let open = page.url.clone();
        let key = format!("browser-page-{}", page.url);
        let shown = page
            .url
            .trim_start_matches("https://")
            .trim_start_matches("http://")
            .to_owned();
        list = list.child(
            row()
                .key(key)
                .role("button")
                .label(page.url.as_str())
                .w_full()
                .center_y()
                .gap(8.0)
                .px(8.0)
                .py(6.0)
                .radius(6.0)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child(label(shown.as_str(), 12.0, 500.0, TEXT).truncate())
                        .child(label(
                            if page.kind == "search" {
                                "Searched"
                            } else {
                                "Fetched"
                            },
                            11.0,
                            450.0,
                            MUTED,
                        )),
                )
                .on_press(move |s: &mut State| s.browser_open_page(open.clone())),
        );
    }
    list
}

fn browser_page(state: &State) -> El {
    let mut panel = col()
        .key("browser-page")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .padding(14.0)
        .gap(10.0)
        .fill(color(BASE))
        .child(
            row()
                .key("browser-toolbar")
                .w_full()
                .center_y()
                .justify_end()
                .child(button(
                    "browser-refresh",
                    "Refresh",
                    false,
                    !state.browser_busy,
                    State::refresh_browser,
                )),
        );
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let mut body = col()
        .key("browser-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(12.0)
        .scroll(ScrollSpec::default());
    if !state.session_pages.is_empty() {
        body = body.child(session_pages(state));
    }
    let Some(browser) = &state.browser else {
        body = body.child(label(
            if state.browser_busy {
                "Reading the browser state..."
            } else {
                "Browser state has not been loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
        return panel.child(body);
    };

    let available = browser.available != Some(false);
    let started = browser.started.unwrap_or(false);
    let headful = browser.headful.unwrap_or(false);
    let loading = browser.loading.unwrap_or(false);

    let mut facts = vec![if started {
        "running".to_owned()
    } else {
        "stopped".to_owned()
    }];
    if headful {
        facts.push("separate window".into());
    }
    if loading {
        facts.push("loading".into());
    }
    if state.browser_watching {
        facts.push("live view".into());
    }
    if let Some(title) = browser.title.as_ref().filter(|title| !title.is_empty()) {
        facts.push(title.clone());
    }
    body = body.child(label(facts.join(" | "), 12.5, 500.0, MUTED).wrap_anywhere());
    if let Some(url) = &browser.url {
        body = body.child(label(url.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
    }
    if let Some(message) = &state.browser_status {
        body = body.child(
            label(
                message.as_str(),
                12.5,
                500.0,
                if browser.ok { MUTED } else { ERROR },
            )
            .wrap_anywhere(),
        );
    }
    if !available {
        body = body.child(label(
            "A browser cannot be started on this gateway.",
            15.0,
            600.0,
            TEXT,
        ));
        if let Some(reason) = &browser.reason {
            body = body.child(label(reason.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
        }
        return panel.child(body);
    }

    let mut controls = row()
        .w_full()
        .center_y()
        .gap(6.0)
        .child(
            button(
                "browser-back",
                "Back",
                false,
                started && browser.can_back.unwrap_or(false) && !state.browser_busy,
                |s: &mut State| s.browser_nav("back"),
            )
            .help(crate::i18n::localize("Go back".into())),
        )
        .child(
            button(
                "browser-forward",
                "Forward",
                false,
                started && browser.can_forward.unwrap_or(false) && !state.browser_busy,
                |s: &mut State| s.browser_nav("forward"),
            )
            .help(crate::i18n::localize("Go forward".into())),
        )
        .child(
            button(
                "browser-reload",
                "Reload",
                false,
                started && !state.browser_busy,
                |s: &mut State| s.browser_nav("reload"),
            )
            .help(crate::i18n::localize("Reload the page".into())),
        );
    if loading {
        controls = controls.child(
            button(
                "browser-stop",
                "Stop",
                false,
                !state.browser_busy,
                |s: &mut State| s.browser_nav("stop"),
            )
            .help(crate::i18n::localize("Stop loading".into())),
        );
    }
    let mut address = text_input(&state.browser_url, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("browser-url")
        .label(crate::i18n::localize("Address".into()))
        .grow(1.0)
        .min_w(0.0)
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Enter a URL".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.browser_url)
        .on_submit(|s: &mut State, _| s.browser_open_url());
    if state.browser_busy {
        address = address.disabled(true);
    }
    controls = controls
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .radius(6.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(address),
        )
        .child(button(
            "browser-open-url",
            "Open",
            true,
            !state.browser_busy,
            State::browser_open_url,
        ));
    body = body.child(controls);
    if started {
        let mut extra = row().w_full().gap(6.0).child(button(
            "browser-new-tab",
            "New tab",
            false,
            !state.browser_busy,
            State::browser_new_tab,
        ));
        extra = if headful {
            extra.child(button(
                "browser-show-here",
                "Show here",
                false,
                !state.browser_busy,
                |s: &mut State| s.browser_mode(false),
            ))
        } else {
            extra.child(button(
                "browser-pop-out",
                "Pop out",
                false,
                !state.browser_busy,
                |s: &mut State| s.browser_mode(true),
            ))
        };
        extra = extra.child(button(
            "browser-close-surface",
            "Close browser",
            false,
            !state.browser_busy,
            State::browser_close_surface,
        ));
        body = body.child(extra);
    }

    if started
        && let Some(tabs) = &state.browser_tabs
        && !tabs.is_empty()
    {
        body = body.child(label("Tabs", 15.0, 600.0, MUTED));
        let mut strip = col()
            .w_full()
            .gap(4.0)
            .max_h(140.0)
            .scroll(ScrollSpec::default());
        for tab in tabs {
            strip = strip.child(browser_tab_row(state, tab, tabs.len()));
        }
        body = body.child(strip);
    }

    if started && headful {
        body = body.child(label(
            "The browser is showing in its own window. Use Show here to bring it back into this page.",
            12.5,
            500.0,
            MUTED,
        )
        .wrap_anywhere());
    } else if started {
        let mut stage = col()
            .key("browser-stage")
            .w_full()
            .h(crate::app::BROWSER_STAGE_HEIGHT)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .help(crate::i18n::localize(
                "Click, type and scroll in the page".into(),
            ))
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
            stage = stage.child(col().w_full().h_full().center().child(label(
                if state.browser_busy {
                    "Capturing the page..."
                } else {
                    "No frame yet. Press Refresh."
                },
                12.5,
                500.0,
                MUTED,
            )));
        }
        body = body.child(stage);
    } else {
        body = body.child(label(
            "The browser is not running. Enter a URL above to start it.",
            13.0,
            500.0,
            MUTED,
        ));
    }

    if started
        && let Some(refs) = &state.browser_refs
        && !refs.is_empty()
    {
        body = body.child(label("Page actions", 15.0, 600.0, MUTED));
        let mut list = col()
            .w_full()
            .gap(4.0)
            .max_h(200.0)
            .scroll(ScrollSpec::default());
        for reference in refs.iter().take(60) {
            list = list.child(browser_ref_row(state, reference));
        }
        body = body.child(list);
    }

    if started
        && let Some(page_text) = &state.browser_text
        && !page_text.trim().is_empty()
    {
        body = body.child(label("Page text", 15.0, 600.0, MUTED));
        body = body.child(
            col()
                .w_full()
                .max_h(240.0)
                .scroll(ScrollSpec::default())
                .padding(10.0)
                .radius(8.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    text(page_text)
                        .color(color(TEXT))
                        .font(TextStyle::new(12.0, 450.0).lh(18.0))
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
    }

    if started
        && let Some(console) = &state.browser_console
        && !console.is_empty()
    {
        body = body.child(label("Console", 15.0, 600.0, MUTED));
        let start = console.len().saturating_sub(20);
        let mut lines = col()
            .w_full()
            .gap(2.0)
            .max_h(120.0)
            .scroll(ScrollSpec::default());
        for line in &console[start..] {
            lines = lines.child(
                label(format!("[{}] {}", line.kind, line.text), 11.0, 450.0, MUTED).wrap_anywhere(),
            );
        }
        body = body.child(lines);
    }

    panel.child(body)
}

fn import_export_page(state: &State) -> El {
    let mut panel = col()
        .key("import-export-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(14.0)
        .fill(color(BASE))
        .child(page_bar(
            "Import & export",
            Vec::new(),
            "import-export-close",
            State::close_import_export,
        ));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }

    let mut body = col()
        .key("import-export-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(14.0)
        .scroll(ScrollSpec::default());

    body = body.child(label("Export", 15.0, 600.0, MUTED));
    let selected = state
        .selected
        .as_ref()
        .map_or("No session selected", Session::label);
    let mut export = col()
        .w_full()
        .padding(14.0)
        .gap(8.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            label(
                "Save the open session as a Markdown transcript.",
                13.0,
                500.0,
                TEXT,
            )
            .wrap_anywhere(),
        )
        .child(label(selected, 12.5, 500.0, MUTED).truncate())
        .child(row().w_full().gap(8.0).child(button(
            "session-export-run",
            "Export session",
            true,
            state.selected.is_some() && !state.entries.is_empty() && !state.export_session_busy,
            State::export_session,
        )));
    if state.export_session_busy {
        export = export.child(label("Exporting session...", 12.5, 500.0, MUTED));
    } else if let Some(path) = &state.export_path {
        export = export.child(
            label(
                crate::i18n::fill("Saved to {path}", &[("path", &path)]),
                12.5,
                500.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    } else if let Some(reason) = &state.export_reason {
        export = export.child(label(reason.as_str(), 12.5, 500.0, ERROR).wrap_anywhere());
    } else if state.selected.is_some() && state.entries.is_empty() {
        export = export.child(label(
            "Send a message before exporting this session.",
            12.5,
            500.0,
            MUTED,
        ));
    }
    body = body.child(export);

    body = body.child(label("Trajectory package", 15.0, 600.0, MUTED));
    let job_exists = state.trajectory_export_job.is_some();
    let package_running = state
        .trajectory_export_status
        .as_ref()
        .is_some_and(|status| status.state == "running");
    let mut package = col()
        .w_full()
        .padding(14.0)
        .gap(8.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            label(
                "Bundle every completed turn of the open session as a trajectory package.",
                13.0,
                500.0,
                TEXT,
            )
            .wrap_anywhere(),
        );
    let mut package_actions = row().w_full().gap(8.0).child(button(
        "trajectory-export-start",
        "Export trajectory",
        true,
        state.selected.is_some() && !state.trajectory_export_busy,
        State::export_trajectory,
    ));
    if job_exists {
        package_actions = package_actions.child(button(
            "trajectory-export-check",
            "Check status",
            false,
            !state.trajectory_export_busy,
            State::check_trajectory_export,
        ));
    }
    if job_exists && package_running {
        package_actions = package_actions.child(button(
            "trajectory-export-cancel",
            "Cancel",
            false,
            !state.trajectory_export_busy,
            State::cancel_trajectory_export,
        ));
    }
    package = package.child(package_actions);
    if let Some(status) = &state.trajectory_export_status {
        package = package.child(
            label(
                format!(
                    "{} | {} | {} | {}",
                    status.state,
                    status.phase,
                    status.file_name,
                    status
                        .size_bytes
                        .map(file_size)
                        .unwrap_or_else(|| "-".into())
                ),
                12.5,
                500.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
        if let Some(url) = &status.download_url {
            let link = url.clone();
            let file_name = status.file_name.clone();
            package = package.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .child(
                        text(url.as_str())
                            .color(color(GOLD))
                            .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
                            .wrap_anywhere()
                            .selectable(true)
                            .grow(1.0)
                            .min_w(0.0),
                    )
                    .child(button(
                        "trajectory-export-download",
                        "Download",
                        true,
                        true,
                        move |s: &mut State| s.request_download(&link, &file_name),
                    )),
            );
        }
        if let Some(error) = &status.error {
            package = package.child(label(error.as_str(), 12.0, 500.0, ERROR).wrap_anywhere());
        }
    }
    if let Some(notice) = &state.trajectory_export_notice {
        package = package.child(label(notice.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    }
    if let Some(notice) = &state.download_notice {
        package = package.child(label(notice.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    }
    body = body.child(package);

    body = body.child(label("Session packages", 15.0, 600.0, MUTED));
    let mut packages = col()
        .w_full()
        .padding(14.0)
        .gap(8.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            label(
                "Add a session package someone sent you: an export, a bug report or a trajectory report.",
                13.0,
                500.0,
                TEXT,
            )
            .wrap_anywhere(),
        )
        .child(
            row()
                .w_full()
                .gap(8.0)
                .child(button_with_icon(
                    "import-package",
                    &icons::FILE_IMPORT,
                    "Add a package...",
                    true,
                    !state.import_upload_busy,
                    State::pick_imported_package,
                )),
        );
    if let Some(status) = &state.import_upload_status {
        packages = packages.child(
            row().w_full().gap(8.0).center_y().child(
                label(status.as_str(), 12.5, 500.0, MUTED)
                    .grow(1.0)
                    .wrap_anywhere(),
            ),
        );
    }
    if state.import_again {
        packages = packages.child(row().w_full().gap(8.0).center_y().child(button(
            "import-package-again",
            "Import anyway",
            false,
            !state.import_upload_busy,
            State::import_package_again,
        )));
    }
    body = body.child(packages);

    body = body.child(label("Import", 15.0, 600.0, MUTED));
    let running = state
        .import_status
        .as_ref()
        .is_some_and(|status| status.running);
    let mut import = col()
        .w_full()
        .padding(14.0)
        .gap(10.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE));

    let mut actions = row().w_full().gap(8.0).child(button(
        "import-refresh",
        "Refresh",
        false,
        !state.import_busy,
        State::refresh_import,
    ));
    actions = if running {
        actions.child(button(
            "import-stop",
            "Stop",
            false,
            !state.import_stopping && !state.import_busy,
            State::stop_import,
        ))
    } else {
        actions.child(button(
            "import-run",
            "Start import",
            true,
            !state.import_busy && !state.import_selected.is_empty(),
            State::run_import,
        ))
    };
    import = import.child(actions);

    import = import.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(label("Tier", 12.5, 600.0, MUTED))
            .child(button(
                "import-tier-memory",
                "Memory files",
                state.import_tier == "memory_files",
                true,
                |s: &mut State| s.set_import_tier("memory_files"),
            ))
            .child(button(
                "import-tier-full",
                "Full",
                state.import_tier == "full",
                true,
                |s: &mut State| s.set_import_tier("full"),
            )),
    );

    match &state.import_scan {
        None => {
            import = import.child(label(
                if state.import_busy {
                    "Scanning import sources..."
                } else {
                    "Import sources have not been scanned."
                },
                12.5,
                500.0,
                MUTED,
            ));
        }
        Some(scan) => {
            if !scan.ready {
                import = import.child(
                    label(
                        crate::i18n::fill(
                            "Import is not ready: {reason}",
                            &[("reason", &scan.reason)],
                        ),
                        12.5,
                        500.0,
                        ERROR,
                    )
                    .wrap_anywhere(),
                );
            }
            if scan.platforms.is_empty() {
                import = import.child(label(
                    "No other agent platforms were found on this machine.",
                    12.5,
                    500.0,
                    MUTED,
                ));
            } else {
                let mut list = col().w_full().gap(6.0);
                for entry in &scan.platforms {
                    let name = entry.platform.clone();
                    let selected = state
                        .import_selected
                        .iter()
                        .any(|platform| platform == &entry.platform);
                    let counts = format!(
                        "{} conversations, {} memory files, {} skills, {}",
                        entry.conversations,
                        entry.memory_files,
                        entry.skills,
                        file_size(entry.estimated_size)
                    );
                    let mut row_el = row()
                        .w_full()
                        .center_y()
                        .gap(10.0)
                        .px(10.0)
                        .py(8.0)
                        .radius(8.0)
                        .fill(color(BASE))
                        .border_sides([1.0; 4], color(RULE))
                        .child(
                            col()
                                .grow(1.0)
                                .min_w(0.0)
                                .gap(2.0)
                                .child(label(entry.platform.clone(), 13.0, 600.0, TEXT))
                                .child(mono_label(counts, 11.5, 450.0, MUTED).truncate()),
                        );
                    row_el = row_el.child(button(
                        &format!("import-platform-{name}"),
                        if selected { "Selected" } else { "Add" },
                        selected,
                        entry.scannable && !running && !state.import_busy,
                        move |s: &mut State| s.toggle_import_platform(&name),
                    ));
                    list = list.child(row_el);
                }
                import = import.child(list);
            }
        }
    }

    if let Some(status) = &state.import_status {
        let summary = if status.total > 0 {
            format!(
                "{} of {} sources, {} failed",
                status.submitted, status.total, status.failed
            )
        } else {
            "No sources queued.".into()
        };
        import = import.child(label(
            if status.running {
                crate::i18n::fill("Import running: {summary}", &[("summary", &summary)])
            } else {
                crate::i18n::fill("Last import: {summary}", &[("summary", &summary)])
            },
            12.5,
            500.0,
            if status.running { TEXT } else { MUTED },
        ));
        for (platform, counts) in &status.by_platform {
            import = import.child(label(
                format!(
                    "{platform}: {} of {}, {} failed",
                    counts.submitted, counts.total, counts.failed
                ),
                11.5,
                450.0,
                MUTED,
            ));
        }
    }

    if let Some(notice) = &state.import_notice {
        import = import.child(label(notice.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    }
    body = body.child(import);
    panel.child(body.scroll_bar_styled(overlay_bar()))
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
    panel = panel.child(label("About", 15.0, 600.0, MUTED));
    let Some((raven, server, schema)) = &state.version else {
        return panel.child(label(
            if state.version_busy {
                "Loading version..."
            } else {
                "Version unavailable."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    let line = |name: &str, value: &str| {
        row()
            .w_full()
            .gap(10.0)
            .child(label(name, 13.0, 600.0, TEXT))
            .child(label(value, 13.0, 450.0, MUTED).wrap_anywhere())
    };
    panel = panel
        .child(line("Raven", raven.as_str()))
        .child(line("Server", server.as_str()))
        .child(line("RPC schema", schema.as_str()));
    let mut update = row()
        .w_full()
        .center_y()
        .gap(10.0)
        .child(label("Update", 13.0, 600.0, TEXT))
        .child(
            label(
                if state.checking_update {
                    "Checking for updates...".to_owned()
                } else if let Some(latest) = &state.latest_version {
                    crate::i18n::fill("v{version} is available", &[("version", &latest)])
                } else {
                    "No newer release found".to_owned()
                },
                13.0,
                450.0,
                if state.latest_version.is_some() {
                    GOLD
                } else {
                    MUTED
                },
            )
            .grow(1.0),
        )
        .child(button(
            "about-check-update",
            "Check for updates",
            false,
            !state.checking_update,
            State::check_update,
        ));
    if let Some(latest) = &state.latest_version {
        update = update.child(button(
            "about-upgrade",
            &crate::i18n::fill("Upgrade to v{version}", &[("version", &latest)]),
            true,
            !state.upgrade_busy,
            State::ask_upgrade,
        ));
    }
    panel = panel.child(update);
    if state.confirm_upgrade {
        panel = panel.child(
            col()
                .key("about-upgrade-confirm")
                .w_full()
                .padding(12.0)
                .gap(8.0)
                .radius(9.0)
                .fill(color(WASH))
                .border_sides([1.0; 4], color(AMBER_DP))
                .child(label("Upgrade Raven now?", 13.0, 650.0, GOLD))
                .child(
                    label(
                        "The serving process restarts after the new version is installed.",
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
                            "about-upgrade-cancel",
                            "Cancel",
                            false,
                            true,
                            State::cancel_upgrade,
                        ))
                        .child(button(
                            "about-upgrade-confirm-go",
                            "Upgrade",
                            true,
                            !state.upgrade_busy,
                            State::confirm_upgrade_request,
                        )),
                ),
        );
    }
    if let Some(status) = &state.upgrade_status {
        panel = panel.child(label(status.as_str(), 12.5, 500.0, MUTED).wrap_anywhere());
    }
    panel = panel.child(row().w_full().h(1.0).fill(color(RULE)));
    if let Some(config) = &state.about_config_path {
        panel = panel.child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(label("Config", 13.0, 600.0, TEXT))
                .child(
                    label(config.as_str(), 13.0, 450.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                )
                .child(button(
                    "about-reveal-config",
                    "Show in file manager",
                    false,
                    true,
                    |s: &mut State| s.reveal_place("config"),
                )),
        );
    }
    if let Some(workspace) = &state.about_workspace {
        panel = panel.child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(label("Storage", 13.0, 600.0, TEXT))
                .child(
                    label(workspace.as_str(), 13.0, 450.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                )
                .child(button(
                    "about-reveal-workspace",
                    "Show in file manager",
                    false,
                    true,
                    |s: &mut State| s.reveal_place("workspace"),
                )),
        );
    }
    let repo = "https://github.com/EverMind-AI/Raven";
    panel.child(
        row()
            .w_full()
            .center_y()
            .gap(10.0)
            .child(label("Repository", 13.0, 600.0, TEXT))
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
    )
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

/// The colour a scope wears: gold for what Raven ships, green for what the
/// reader added, dusty blue for what a project folder holds.
fn skill_scope_ink(scope: &str) -> Tone {
    match scope {
        "builtin" => GOLD,
        "project" => CTX_FILES,
        _ => GREEN,
    }
}

fn skill_scope_dot(scope: &str) -> El {
    el().size(7.0, 7.0)
        .radius(2.0)
        .fill(color(skill_scope_ink(scope)))
}

fn skill_tag(text_val: &str, ink: Tone) -> El {
    row()
        .px(6.0)
        .py(1.0)
        .radius(5.0)
        .fill(color(ink).alpha(0.14))
        .child(label(text_val.to_owned(), 10.5, 550.0, ink))
}

fn skill_filter_pill(
    key: &str,
    label_text: &str,
    count: &str,
    selected: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let name = crate::i18n::localize(label_text.to_owned());
    row()
        .key(key)
        .role("button")
        .label(format!("{name} {count}"))
        .focusable(true)
        .h(30.0)
        .px(10.0)
        .gap(6.0)
        .center()
        .radius(15.0)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .child(label(
            name.as_str(),
            12.0,
            600.0,
            if selected { TEXT } else { MUTED },
        ))
        .child(label(
            count,
            11.5,
            600.0,
            if selected { GOLD } else { MUTED },
        ))
        .on_press(action)
}

/// One skill's card: its name and tags, the description under them, and
/// the switch that turns it off or on. A project skill hangs under the
/// folder it came from and carries its own open target.
fn skill_card(state: &State, skill: &ExtSkill, project_dir: Option<&str>) -> El {
    let name = skill.name.clone();
    let blocked = skill.blocked;
    let project_owned = project_dir.map(str::to_owned);
    let open_name = name.clone();
    let open_project = project_owned.clone();
    let in_project = project_dir.is_some();
    let scope = if in_project {
        "project"
    } else if skill.source == "builtin" {
        "builtin"
    } else {
        "global"
    };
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
    let block_project = project_owned;
    let mut toggle = switch_control(
        &switch_key,
        !blocked,
        &name,
        !state.ext_busy,
        move |s: &mut State| {
            s.set_skill_blocked(&block_name, !blocked, block_project.as_deref());
        },
    );
    if in_project {
        toggle = toggle.help(crate::i18n::tr(
            "Blocks this name in every scope, other projects included",
        ));
    }
    let mut body = col().grow(1.0).min_w(0.0).gap(3.0).child(
        row()
            .gap(8.0)
            .center_y()
            .child(
                label(name.as_str(), 13.5, 600.0, GOLD)
                    .key(&open_key)
                    .on_press(move |s: &mut State| {
                        s.open_skill_detail(&open_name, open_project.as_deref());
                    }),
            )
            .child(label(
                if blocked { "Off" } else { "Active" },
                11.0,
                500.0,
                if blocked { MUTED } else { GREEN },
            )),
    );
    let mut tags = row().gap(6.0).center_y();
    if skill.hub {
        tags = tags.child(skill_tag("Skill Hub", GOLD));
    }
    if skill.always {
        tags = tags.child(skill_tag(&crate::i18n::tr("Injected every turn"), MUTED));
    }
    if in_project {
        tags = tags.child(skill_tag(".agents/skills", CTX_FILES));
    }
    if skill.hub || skill.always || in_project {
        body = body.child(tags);
    }
    body = body.child(label(skill.description.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
    row()
        .key(card_key)
        .w_full()
        .center_y()
        .gap(10.0)
        .px(12.0)
        .py(9.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .gap(9.0)
                .center_y()
                .child(
                    col()
                        .size(26.0, 26.0)
                        .center()
                        .radius(CTL_R)
                        .fill(color(skill_scope_ink(scope)).alpha(0.14))
                        .child(glyph(&icons::AI_CONTENT, 14.0, skill_scope_ink(scope))),
                )
                .child(body),
        )
        .child(toggle)
}

fn skill_section(
    key: &str,
    scope: &str,
    title_text: &'static str,
    sub_text: &'static str,
    count: &str,
    children: Vec<El>,
) -> El {
    let mut section = col().key(key).w_full().gap(8.0).child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(skill_scope_dot(scope))
            .child(label(crate::i18n::tr(title_text), 13.0, 600.0, TEXT))
            .child(mono_label(count, 11.5, 500.0, MUTED))
            .child(label(crate::i18n::tr(sub_text), 11.0, 450.0, MUTED)),
    );
    for child in children {
        section = section.child(child);
    }
    section
}

fn skill_hub_card(state: &State) -> El {
    let turn_on = !state.skill_hub_on;
    row()
        .key("skill-hub-card")
        .grow(1.0)
        .min_w(0.0)
        .gap(10.0)
        .padding(14.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            col()
                .size(30.0, 30.0)
                .center()
                .radius(8.0)
                .fill(color(GOLD).alpha(0.14))
                .child(glyph(&icons::SPARKLES, 16.0, GOLD)),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(3.0)
                .child(
                    row()
                        .gap(6.0)
                        .center_y()
                        .child(label("Skill Hub", 12.0, 600.0, GOLD))
                        .child(skill_tag(&crate::i18n::tr("110k+ community skills"), GOLD)),
                )
                .child(
                    label(
                        crate::i18n::tr("Use 110k+ skills from EverMind Skill Hub"),
                        14.0,
                        600.0,
                        TEXT,
                    )
                    .wrap_anywhere(),
                )
                .child(
                    label(
                        crate::i18n::tr(
                            "While on, Raven automatically searches skills in EverMind Skill Hub.",
                        ),
                        11.5,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                ),
        )
        .child(switch_control(
            "skill-hub-switch",
            state.skill_hub_on,
            "Skill Hub",
            !state.ext_busy,
            move |s: &mut State| s.set_skill_hub(turn_on),
        ))
}

fn skill_stat_cell(scope: &str, value: &str, title_text: &'static str) -> El {
    col()
        .grow(1.0)
        .min_w(0.0)
        .gap(2.0)
        .child(label(value, 20.0, 650.0, TEXT))
        .child(
            row()
                .gap(5.0)
                .center_y()
                .child(skill_scope_dot(scope))
                .child(label(crate::i18n::tr(title_text), 11.0, 500.0, MUTED)),
        )
}

fn skill_summary_card(
    builtin: usize,
    global: usize,
    project: Option<usize>,
    enabled: usize,
    total: usize,
) -> El {
    let project_value = project
        .map(|count| count.to_string())
        .unwrap_or_else(|| "\u{2014}".into());
    col()
        .key("skill-summary-card")
        .w(300.0)
        .padding(14.0)
        .gap(9.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .justify_between()
                .child(
                    row()
                        .gap(6.0)
                        .center_y()
                        .child(el().size(7.0, 7.0).radius(4.0).fill(color(GREEN)))
                        .child(label("Active", 12.0, 600.0, TEXT)),
                )
                .child(label(format!("{enabled} / {total}"), 12.0, 600.0, MUTED)),
        )
        .child(
            row()
                .w_full()
                .gap(8.0)
                .child(skill_stat_cell("builtin", &builtin.to_string(), "Built-in"))
                .child(skill_stat_cell("global", &global.to_string(), "Global"))
                .child(skill_stat_cell("project", &project_value, "Project")),
        )
}

/// The detail of one skill: its metadata and the body of its SKILL.md.
/// The directory a skill's manifest lives in: the inspector's path with the
/// SKILL.md cut off, as the uninstall text names it.
fn skill_dir_path(path: &str) -> String {
    let trimmed = path.trim().trim_end_matches(['/', '\\']);
    trimmed
        .strip_suffix("SKILL.md")
        .map(|dir| dir.trim_end_matches(['/', '\\']).to_owned())
        .unwrap_or_else(|| trimmed.to_owned())
}

/// The files a skill carries, with the manifest every skill has when the
/// inspector names none.
fn skill_files(files: &[String]) -> Vec<String> {
    if files.is_empty() {
        vec!["SKILL.md".to_owned()]
    } else {
        files.to_vec()
    }
}

/// When and how the hub installed a skill, and the safety score it bore.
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

/// The snapshot row behind the skill whose detail is showing, from the
/// project list when it hangs under a folder and from the extension list
/// otherwise.
fn skill_detail_row(state: &State, name: &str) -> Option<ExtSkill> {
    if state.skill_detail_project.is_some() {
        return state
            .project_reply
            .as_ref()?
            .project_skills
            .iter()
            .find(|skill| skill.name == name)
            .cloned();
    }
    state
        .ext_skills
        .iter()
        .find(|skill| skill.name == name)
        .cloned()
}

fn skill_detail_page(state: &State) -> El {
    let mut panel = col()
        .key("skill-detail-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(12.0)
        .fill(color(PAGE));
    let info = state.skill_detail.as_ref().map(|detail| &detail.info);
    let name = info
        .map(|info| info.name.as_str())
        .filter(|name| !name.is_empty())
        .unwrap_or(state.skill_detail_name.as_str());
    let display_name = if name.is_empty() { "Skill" } else { name };
    let project_dir = state.skill_detail_project.clone();
    let facts = skill_detail_row(state, name);
    let blocked = facts.as_ref().is_some_and(|skill| skill.blocked);
    let hub = facts.as_ref().is_some_and(|skill| skill.hub) || info.is_some_and(|info| info.hub);
    let scope = if project_dir.is_some() {
        "project"
    } else if facts
        .as_ref()
        .is_some_and(|skill| skill.source == "builtin")
    {
        "builtin"
    } else {
        "global"
    };
    let scope_label = match scope {
        "project" => crate::i18n::tr("Project"),
        "builtin" => crate::i18n::tr("Built-in"),
        _ => crate::i18n::tr("Global"),
    };
    let mut tags = row().key("skill-detail-tags").gap(6.0).center_y();
    tags = tags.child(skill_tag(&scope_label, skill_scope_ink(scope)));
    if let Some(dir) = project_dir.as_deref() {
        tags = tags.child(skill_tag(workdir_base(dir), CTX_FILES));
    }
    if let Some(version) = info
        .and_then(|info| info.install.as_ref())
        .map(|install| install.version.as_str())
        .filter(|version| !version.is_empty())
    {
        tags = tags.child(skill_tag(version, MUTED));
    }
    if info.is_some_and(|info| info.always) {
        tags = tags.child(skill_tag(&crate::i18n::tr("Injected every turn"), GOLD));
    }
    if hub {
        tags = tags.child(skill_tag("Skill Hub", GOLD));
    }
    let title_col = col()
        .gap(5.0)
        .min_w(0.0)
        .child(
            label(display_name.to_owned(), FS_PAGE, 600.0, TEXT)
                .key("skill-detail-name")
                .truncate(),
        )
        .child(tags);
    let mut controls = row().gap(8.0).center_y();
    if facts.is_some() {
        let block_name = name.to_owned();
        let block_project = project_dir.clone();
        controls = controls.child(switch_control(
            "skill-detail-switch",
            !blocked,
            name,
            !state.ext_busy,
            move |s: &mut State| {
                s.set_skill_blocked(&block_name, !blocked, block_project.as_deref());
            },
        ));
    }
    controls = controls.child(icon_button(
        "skill-detail-close",
        &icons::CLOSE,
        "Close",
        false,
        true,
        State::close_skill_detail,
    ));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .gap(12.0)
            .child(title_col)
            .child(controls),
    );
    let mut body = col()
        .key("skill-detail-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(10.0);
    if state.skill_detail_busy {
        body = body.child(label("Loading skill...", 13.0, 500.0, MUTED));
    } else if let Some(error) = &state.error {
        body = body.child(label(error.as_str(), 13.0, 500.0, ERROR).wrap_anywhere());
    } else if let Some(info) = info {
        if !info.description.is_empty() {
            body = body.child(label(info.description.as_str(), 13.5, 500.0, TEXT).wrap_anywhere());
        }
        let mut files = row().key("skill-detail-files").gap(6.0);
        for file in skill_files(&info.files) {
            let open_file = file.clone();
            files = files.child(
                row()
                    .key(format!("skill-file-{file}"))
                    .gap(6.0)
                    .center_y()
                    .px(7.0)
                    .py(3.0)
                    .radius(6.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(
                        text(file.clone())
                            .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                            .color(color(TEXT)),
                    )
                    .child(
                        row()
                            .key(format!("skill-open-file-{file}"))
                            .role("button")
                            .label(crate::i18n::fill("Open {file}", &[("file", &file)]))
                            .focusable(true)
                            .px(5.0)
                            .py(1.0)
                            .radius(4.0)
                            .hover_fill(color(WASH))
                            .gap(4.0)
                            .child(glyph(&icons::LINK_SQUARE, 11.0, GOLD))
                            .child(label("Open", 10.5, 600.0, GOLD))
                            .on_press(move |s: &mut State| s.open_skill_file(&open_file)),
                    ),
            );
        }
        body = body.child(files);
        if project_dir.is_some() && !info.path.is_empty() {
            body = body.child(label(info.path.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
        }
        if let Some(line) = skill_install_line(info) {
            body = body.child(label(line.as_str(), 11.5, 450.0, MUTED));
        }
        let kit = raven_kit(light_mode());
        let code_surface = "skill-detail".to_owned();
        let code_copied = state.code_copied_block(&code_surface);
        body = body.child(
            Markdown::new(&info.body)
                .key("skill-detail-markdown")
                .selectable(true)
                .wrap_code(true)
                .code_frame(code_copy_frame(code_surface.clone(), code_copied))
                .code_frame_key((light_mode(), code_surface, code_copied))
                .render(&prose(&kit)),
        );
    } else {
        body = body.child(label(
            "This skill is not known to the host.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    if let Some(status) = &state.ext_status {
        body = body.child(label(status.as_str(), 11.5, 450.0, MUTED));
    }
    panel = panel.child(
        body.scroll(ScrollSpec::default())
            .scroll_bar_styled(overlay_bar()),
    );
    let mut footer = row().w_full().center_y().gap(8.0).pt(4.0);
    if project_dir.is_some() {
        footer = footer.child(label(
            crate::i18n::tr("Project-scoped file - edit or remove in your repository"),
            11.5,
            450.0,
            MUTED,
        ));
    } else if hub && info.is_some() {
        if state.skill_uninstall_confirm {
            let dir = info
                .map(|info| skill_dir_path(&info.path))
                .filter(|path| !path.is_empty())
                .unwrap_or_else(|| name.to_owned());
            let title = crate::i18n::fill("Uninstall {name}?", &[("name", name)]);
            let detail =
                crate::i18n::fill("Removes the whole directory {path}.", &[("path", &dir)]);
            footer = footer.child(
                row()
                    .key("skill-uninstall-confirm")
                    .gap(8.0)
                    .center_y()
                    .child(label(title.as_str(), 12.0, 600.0, TEXT))
                    .child(label(detail.as_str(), 11.5, 450.0, MUTED))
                    .child(button(
                        "skill-uninstall-cancel",
                        "Cancel",
                        false,
                        !state.skill_uninstall_busy,
                        State::cancel_uninstall_skill,
                    ))
                    .child(button(
                        "skill-uninstall-confirm-button",
                        "Uninstall",
                        true,
                        !state.skill_uninstall_busy,
                        State::confirm_uninstall_skill,
                    )),
            );
        } else {
            footer = footer.child(button(
                "skill-detail-uninstall",
                "Uninstall",
                false,
                !state.skill_uninstall_busy,
                State::ask_uninstall_skill,
            ));
        }
    }
    footer = footer.child(el().grow(1.0)).child(button(
        "skill-detail-done",
        "Done",
        false,
        true,
        State::close_skill_detail,
    ));
    panel.child(footer)
}

fn skills_page(state: &State, layout: Layout) -> El {
    let mut panel = col()
        .key("skills-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(14.0)
        .fill(color(PAGE));
    panel = panel.child(page_bar(
        shared_word("gui.skillsTools.title", "Skills & Tools").as_str(),
        if layout.width > COMPACT {
            vec![skills_tab_row(state)]
        } else {
            Vec::new()
        },
        "skills-close",
        State::close_skills,
    ));
    if layout.width <= COMPACT {
        panel = panel.child(skills_tab_row(state));
    }
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    match state.skills_tab {
        SkillsTab::Skills => panel = panel.child(skills_list(state)),
        SkillsTab::Tools => panel = panel.child(tools_list(state)),
        SkillsTab::Mcp => panel = panel.child(mcp_list(state)),
        SkillsTab::Plugins => panel = panel.child(plugins_list(state)),
    }
    if let Some(status) = &state.ext_status {
        panel = panel.child(label(status.as_str(), 12.5, 500.0, MUTED));
    }
    panel
}

fn skills_tab_row(state: &State) -> El {
    let skills_label = shared_word("gui.skillsTools.tabs.skills", "Skills");
    let tools_label = shared_word("gui.skillsTools.tabs.tools", "Tools");
    let mcp_label = shared_word("gui.skillsTools.tabs.mcp", "MCP");
    let plugins_label = shared_word("gui.skillsTools.tabs.plugins", "Plugins");
    let aria = shared_word("gui.skillsTools.tabs.aria", "Skills & Tools sections");
    let bar = segmented_control(
        "skills-tabs",
        vec![
            segmented_tab(
                "skills-tab-skills",
                skills_label.as_str(),
                state.skills_tab == SkillsTab::Skills,
                Some(&icons::AI_CONTENT),
                |s: &mut State| s.set_skills_tab(SkillsTab::Skills),
            ),
            segmented_tab(
                "skills-tab-tools",
                tools_label.as_str(),
                state.skills_tab == SkillsTab::Tools,
                Some(&icons::TOOLS),
                |s: &mut State| s.set_skills_tab(SkillsTab::Tools),
            ),
            segmented_tab(
                "skills-tab-mcp",
                mcp_label.as_str(),
                state.skills_tab == SkillsTab::Mcp,
                Some(&icons::PLUG),
                |s: &mut State| s.set_skills_tab(SkillsTab::Mcp),
            ),
            segmented_tab(
                "skills-tab-plugins",
                plugins_label.as_str(),
                state.skills_tab == SkillsTab::Plugins,
                Some(&icons::PLUGINS),
                |s: &mut State| s.set_skills_tab(SkillsTab::Plugins),
            ),
        ],
    );
    bar.role("tablist").label(aria)
}

fn project_folder_menu(state: &State) -> El {
    let mut list = col()
        .key("skill-project-menu")
        .w_full()
        .gap(4.0)
        .padding(8.0)
        .radius(8.0)
        .fill(color(BASE))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear());
    let mut dirs: Vec<String> = Vec::new();
    if let Some(session) = state.selected.as_ref()
        && let Some(dir) = session
            .workdir
            .as_deref()
            .map(str::trim)
            .filter(|dir| !dir.is_empty())
    {
        dirs.push(dir.to_owned());
    }
    for dir in state.recent_workdirs() {
        if !dirs.iter().any(|seen| seen == &dir) {
            dirs.push(dir);
        }
    }
    if !dirs.is_empty() {
        let current = state.effective_project_dir();
        for (index, dir) in dirs.iter().enumerate() {
            let choose = dir.clone();
            let chosen = current.as_deref() == Some(dir.as_str());
            list = list.child(
                row()
                    .key(format!("skill-project-pick-{index}"))
                    .role("button")
                    .label(dir.clone())
                    .focusable(!state.project_busy)
                    .disabled(state.project_busy)
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .px(8.0)
                    .py(5.0)
                    .radius(6.0)
                    .hover_fill(color(WASH))
                    .child(glyph(
                        &icons::FOLDER,
                        12.0,
                        if chosen { GOLD } else { MUTED },
                    ))
                    .child(
                        label(
                            workdir_base(dir),
                            12.0,
                            550.0,
                            if chosen { TEXT } else { MUTED },
                        )
                        .truncate(),
                    )
                    .on_press(move |s: &mut State| s.select_project_dir(Some(choose.clone()))),
            );
        }
        list = list.child(el().w_full().h(1.0).fill(color(RULE)));
    }
    list.child(
        row()
            .key("skill-project-browse")
            .role("button")
            .label(crate::i18n::tr("Browse folders..."))
            .focusable(!state.project_busy)
            .disabled(state.project_busy)
            .w_full()
            .center_y()
            .gap(8.0)
            .px(8.0)
            .py(5.0)
            .radius(6.0)
            .hover_fill(color(WASH))
            .child(glyph(&icons::FOLDER, 12.0, CTX_FILES))
            .child(label(
                crate::i18n::tr("Browse folders..."),
                12.0,
                550.0,
                TEXT,
            ))
            .on_press(State::open_project_browser),
    )
}

fn project_browser_panel(state: &State) -> El {
    let mut panel = col()
        .key("skill-project-browser")
        .w_full()
        .gap(8.0)
        .padding(8.0)
        .radius(8.0)
        .fill(color(BASE))
        .border_sides([1.0; 4], color(RULE))
        .transition(appear());
    let parent = state
        .project_browser
        .as_ref()
        .and_then(|listing| listing.parent.clone());
    let mut nav = row()
        .key("skill-project-browser-nav")
        .w_full()
        .center_y()
        .gap(6.0)
        .child(button_with_icon(
            "skill-project-home",
            &icons::HOME,
            "Home",
            false,
            !state.project_browser_busy,
            |s: &mut State| s.browse_project_dir(None),
        ))
        .child(button_with_icon(
            "skill-project-up",
            &icons::ARROW_UP_01,
            "Up",
            false,
            parent.is_some() && !state.project_browser_busy,
            move |s: &mut State| {
                if let Some(parent) = parent.clone() {
                    s.browse_project_dir(Some(parent));
                }
            },
        ));
    nav = nav.child(
        text_input(
            &state.project_path_input,
            TextStyle::new(12.0, 450.0).lh(18.0),
        )
        .key("skill-project-path")
        .label(crate::i18n::localize("Folder path".into()))
        .grow(1.0)
        .min_w(0.0)
        .h(30.0)
        .px(8.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Folder path".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.project_path_input)
        .on_submit(|s: &mut State, _| s.go_project_path()),
    );
    panel = panel.child(nav);
    if let Some(error) = &state.project_browser_error {
        panel = panel.child(label(error.as_str(), 12.0, 500.0, ERROR).wrap_anywhere());
    }
    if let Some(listing) = &state.project_browser {
        if !listing.roots.is_empty() {
            let mut roots = row()
                .key("skill-project-roots")
                .w_full()
                .gap(6.0)
                .center_y()
                .child(label(crate::i18n::tr("Drives"), 11.5, 600.0, MUTED));
            for (index, root) in listing.roots.iter().enumerate() {
                let path = root.path.clone();
                roots = roots.child(
                    row()
                        .key(format!("skill-project-root-{index}"))
                        .role("button")
                        .label(root.name.clone())
                        .focusable(!state.project_browser_busy)
                        .disabled(state.project_browser_busy)
                        .px(7.0)
                        .py(2.0)
                        .radius(5.0)
                        .fill(color(PANEL))
                        .border_sides([1.0; 4], color(RULE))
                        .hover_fill(color(WASH))
                        .child(glyph(
                            &icons::HARD_DRIVE,
                            12.0,
                            if root.ok { MUTED } else { ERROR },
                        ))
                        .child(label(
                            root.name.as_str(),
                            11.5,
                            550.0,
                            if root.ok { TEXT } else { MUTED },
                        ))
                        .on_press(move |s: &mut State| s.browse_project_dir(Some(path.clone()))),
                );
            }
            panel = panel.child(roots);
        }
        let mut entries = col().key("skill-project-entries").w_full().gap(2.0);
        if listing.entries.is_empty() {
            entries = entries.child(label(crate::i18n::tr("No subfolders"), 12.0, 450.0, MUTED));
        }
        for (index, entry) in listing.entries.iter().enumerate() {
            let target = entry.path.clone();
            entries = entries.child(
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
                    .py(4.0)
                    .radius(6.0)
                    .hover_fill(color(WASH))
                    .child(glyph(
                        &icons::FOLDER,
                        12.0,
                        if entry.ok { CTX_FILES } else { MUTED },
                    ))
                    .child(
                        label(
                            entry.name.as_str(),
                            12.0,
                            500.0,
                            if entry.ok { TEXT } else { MUTED },
                        )
                        .truncate(),
                    )
                    .on_press(move |s: &mut State| s.browse_project_dir(Some(target.clone()))),
            );
        }
        panel = panel.child(entries);
    } else if state.project_browser_busy {
        panel = panel.child(label(
            crate::i18n::tr("Loading folders..."),
            12.0,
            450.0,
            MUTED,
        ));
    }
    let current_ok = state
        .project_browser
        .as_ref()
        .is_some_and(|listing| listing.ok);
    let no_path = state
        .project_browser
        .as_ref()
        .map(|listing| listing.path.is_empty())
        .unwrap_or(true);
    let mut use_button = button(
        "skill-project-use",
        "Use this folder",
        true,
        current_ok && !state.project_browser_busy,
        State::use_project_folder,
    );
    if !current_ok && !no_path {
        use_button = use_button.help(crate::i18n::tr("This folder cannot be selected"));
    }
    panel.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(button(
                "skill-project-back",
                "Back",
                false,
                true,
                State::back_project_menu,
            ))
            .child(el().grow(1.0))
            .child(use_button),
    )
}

fn project_section(state: &State, dir: Option<&str>, rows: &[&ExtSkill], query: &str) -> El {
    let count = if dir.is_some() {
        skill_list_count(rows)
    } else {
        "\u{2014}".into()
    };
    let mut children: Vec<El> = Vec::new();
    if let Some(dir) = dir {
        let turn_on = !state.project_skills_on;
        let bar = row()
            .key("skill-project-bar")
            .w_full()
            .center_y()
            .gap(9.0)
            .padding(10.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(glyph(&icons::FOLDER, 14.0, CTX_FILES))
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(2.0)
                    .child(label(workdir_base(dir), 13.0, 600.0, TEXT).truncate())
                    .child(label(dir.to_owned(), 11.0, 450.0, MUTED).truncate()),
            )
            .child(
                switch_control(
                    "skill-project-switch",
                    state.project_skills_on,
                    "Project skills",
                    !state.ext_busy,
                    move |s: &mut State| s.set_project_skills(turn_on),
                )
                .help(crate::i18n::tr("Applies to every project")),
            )
            .child(button(
                "skill-project-change",
                "Change folder",
                false,
                !state.project_busy,
                State::toggle_project_menu,
            ));
        children.push(bar);
        if state.project_menu_open {
            children.push(if state.project_browser_open {
                project_browser_panel(state)
            } else {
                project_folder_menu(state)
            });
        }
        if let Some(error) = &state.project_error {
            children.push(label(error.as_str(), 12.0, 500.0, ERROR).wrap_anywhere());
        } else if state.project_busy {
            children.push(label(crate::i18n::tr("Loading..."), 12.0, 450.0, MUTED));
        } else if state.project_reply.is_some() {
            if rows.is_empty() {
                let message = if query.trim().is_empty() {
                    crate::i18n::tr("No project skills found under .agents/skills for this folder")
                } else {
                    crate::i18n::tr("No matching skill")
                };
                children.push(label(message, 12.0, 450.0, MUTED).wrap_anywhere());
            } else {
                for skill in rows {
                    children.push(skill_card(state, skill, Some(dir)));
                }
            }
        } else {
            children.push(label(
                crate::i18n::tr("No project skills loaded."),
                12.0,
                450.0,
                MUTED,
            ));
        }
    } else {
        let empty = col()
            .key("skill-project-empty")
            .w_full()
            .gap(6.0)
            .padding(16.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(glyph(&icons::FOLDER, 20.0, MUTED))
            .child(label("Select a project directory", 13.5, 600.0, TEXT))
            .child(
                label(
                    crate::i18n::tr(
                        "Pick a local project folder to inspect and toggle skills under its .agents/skills directory.",
                    ),
                    12.0,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            )
            .child(button(
                "skill-project-choose",
                "Choose project folder",
                true,
                !state.project_busy,
                State::open_project_browser,
            ));
        children.push(empty);
        if state.project_menu_open {
            children.push(if state.project_browser_open {
                project_browser_panel(state)
            } else {
                project_folder_menu(state)
            });
        }
    }
    skill_section(
        "skill-section-project",
        "project",
        "Project",
        "From the selected project's .agents/skills",
        &count,
        children,
    )
}

fn skills_list(state: &State) -> El {
    let mut page = col()
        .key("skills-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(12.0);
    let dir = state.effective_project_dir();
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
    let project_all: Vec<&ExtSkill> = state
        .project_reply
        .as_ref()
        .map(|reply| reply.project_skills.iter().collect())
        .unwrap_or_default();
    let total_all = builtin_all.len() + global_all.len() + project_all.len();
    let enabled_all = builtin_all.iter().filter(|skill| !skill.blocked).count()
        + global_all.iter().filter(|skill| !skill.blocked).count()
        + if state.project_skills_on {
            project_all.iter().filter(|skill| !skill.blocked).count()
        } else {
            0
        };
    page = page.child(row().w_full().gap(12.0).child(skill_hub_card(state)).child(
        skill_summary_card(
            builtin_all.len(),
            global_all.len(),
            dir.as_ref().map(|_| project_all.len()),
            enabled_all,
            total_all,
        ),
    ));
    let project_count_text = if dir.is_some() {
        skill_list_count(&project_all)
    } else {
        "\u{2014}".into()
    };
    let filters = row()
        .key("skill-filters")
        .role("group")
        .label(crate::i18n::tr("Filter skills by scope"))
        .gap(6.0)
        .child(skill_filter_pill(
            "skill-filter-all",
            "All",
            &total_all.to_string(),
            state.skill_filter == SkillFilter::All,
            |s: &mut State| s.set_skill_filter(SkillFilter::All),
        ))
        .child(skill_filter_pill(
            "skill-filter-builtin",
            "Built-in",
            &builtin_all.len().to_string(),
            state.skill_filter == SkillFilter::Builtin,
            |s: &mut State| s.set_skill_filter(SkillFilter::Builtin),
        ))
        .child(skill_filter_pill(
            "skill-filter-global",
            "Global",
            &global_all.len().to_string(),
            state.skill_filter == SkillFilter::Global,
            |s: &mut State| s.set_skill_filter(SkillFilter::Global),
        ))
        .child(skill_filter_pill(
            "skill-filter-project",
            "Project",
            &project_count_text,
            state.skill_filter == SkillFilter::Project,
            |s: &mut State| s.set_skill_filter(SkillFilter::Project),
        ));
    let search = text_input(&state.skill_search, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("skill-search")
        .label(crate::i18n::localize("Search skills".into()))
        .w(240.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Search skills".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.skill_search);
    let prompt = crate::i18n::tr(
        "Help me find a skill on Skill Hub and install it. My requirements are as follows:",
    );
    let add = row()
        .key("skill-add")
        .role("button")
        .label(crate::i18n::tr("Add skill"))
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
        .child(label(crate::i18n::tr("Add skill"), 12.5, 600.0, TEXT))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
            s.add_skill_prompt(&prompt);
            tx.focus("composer", true);
        });
    page = page.child(
        row()
            .w_full()
            .center_y()
            .gap(10.0)
            .child(filters)
            .child(el().grow(1.0))
            .child(search)
            .child(add),
    );
    let query = state.skill_search.text.trim().to_lowercase();
    let builtin: Vec<&ExtSkill> = builtin_all
        .iter()
        .copied()
        .filter(|skill| skill_matches(&query, skill))
        .collect();
    let global: Vec<&ExtSkill> = global_all
        .iter()
        .copied()
        .filter(|skill| skill_matches(&query, skill))
        .collect();
    let project_rows: Vec<&ExtSkill> = project_all
        .iter()
        .copied()
        .filter(|skill| skill_matches(&query, skill))
        .collect();
    let show_builtin = matches!(state.skill_filter, SkillFilter::All | SkillFilter::Builtin);
    let show_global = matches!(state.skill_filter, SkillFilter::All | SkillFilter::Global);
    let show_project = matches!(state.skill_filter, SkillFilter::All | SkillFilter::Project);
    if show_builtin && !builtin.is_empty() {
        let cards = builtin
            .iter()
            .map(|skill| skill_card(state, skill, None))
            .collect();
        page = page.child(skill_section(
            "skill-section-builtin",
            "builtin",
            "Built-in",
            "Included with Raven",
            &skill_list_count(&builtin),
            cards,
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
            "Global",
            "Available across all conversations",
            &skill_list_count(&global),
            cards,
        ));
    }
    if show_project
        && (query.is_empty()
            || !project_rows.is_empty()
            || state.skill_filter == SkillFilter::Project)
    {
        page = page.child(project_section(
            state,
            dir.as_deref(),
            &project_rows,
            &query,
        ));
    }
    let no_hit = !query.is_empty()
        && (!show_builtin || builtin.is_empty())
        && (!show_global || global.is_empty())
        && (!show_project || project_rows.is_empty());
    if no_hit {
        page = page.child(
            col()
                .key("skill-no-match")
                .w_full()
                .padding(16.0)
                .radius(8.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(label("No matching skill", 13.0, 500.0, MUTED)),
        );
    }
    page_scroll(page, "skills-list")
}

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
const CONFIGURABLE_TOOLS: [&str; 6] = [
    "web_search",
    "web_fetch",
    "image_generate",
    "text_to_speech",
    "video_generate",
    "understand_media",
];

fn tool_group_title(group: &str) -> &'static str {
    match group {
        "file" => "Files",
        "knowledge" => "Knowledge bases",
        "run" => "Execution",
        "net" => "Web",
        "generate" => "Generation",
        "collab" => "Collaboration",
        "skills" => "Skills and playbooks",
        "memory" => "Memory",
        "search" => "Meta tools",
        _ => "Tools",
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

/// The glyph a tool call's transcript row wears: the web client's call
/// catalogue, with a failed call wearing the error mark instead.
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

fn tool_group_chip(key: &str, label_text: &str, count: &str, selected: bool, group: &str) -> El {
    let group = group.to_owned();
    let name = crate::i18n::localize(label_text.to_owned());
    row()
        .key(key)
        .role("button")
        .label(format!("{name} {count}"))
        .focusable(true)
        .h(28.0)
        .px(9.0)
        .gap(5.0)
        .center()
        .radius(14.0)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .child(label(
            name.as_str(),
            11.5,
            600.0,
            if selected { TEXT } else { MUTED },
        ))
        .child(label(
            count,
            11.0,
            600.0,
            if selected { GOLD } else { MUTED },
        ))
        .on_press(move |s: &mut State| s.set_tool_group(&group))
}

/// A configurable tool's one-line state: what it runs on and whether that is
/// ready, or the missing key or model that holds it back.
fn tool_summary(state: &State, tool: &ExtTool) -> (String, Tone, bool) {
    let on = state.tool_enabled(tool);
    if !on {
        return (crate::i18n::tr("Off"), MUTED, false);
    }
    if tool.name == "web_search" || tool.name == "web_fetch" {
        let vendor = web_vendor(state, &tool.name);
        let label = web_vendor_label(&vendor).to_owned();
        if tool_blocker(state, &tool.name) == "key" {
            return (
                format!("{label} \u{b7} {}", crate::i18n::tr("Needs API key")),
                ERROR,
                true,
            );
        }
        let keyless = if tool.name == "web_search" {
            vendor == "keenable"
        } else {
            vendor == "jina" || vendor == "keenable"
        };
        let tail = crate::i18n::tr(if keyless {
            "No API key required"
        } else {
            "Ready"
        });
        return (format!("{label} \u{b7} {tail}"), GREEN, false);
    }
    if let Some(role) = tool_role_of(&tool.name) {
        if tool_blocker(state, &tool.name) == "model" {
            return (crate::i18n::tr("Needs model"), ERROR, true);
        }
        if let Some(value) = role_value(state, role) {
            return (value.model, GREEN, false);
        }
    }
    (crate::i18n::tr("Ready"), GREEN, false)
}

fn configurable_tool_card(state: &State, tool: &ExtTool) -> El {
    let name = tool.name.clone();
    let on = state.tool_enabled(tool);
    let (summary, ink, needs) = tool_summary(state, tool);
    let configurable = name == "web_search" || name == "web_fetch" || tool_role_of(&name).is_some();
    let cue = if on && !needs && configurable {
        "Change"
    } else {
        "Configure"
    };
    let open_name = name.clone();
    let toggle_name = name.clone();
    let blocker = tool_blocker(state, &name);
    let control = switch_control(
        &format!("tool-switch-{name}"),
        on,
        &name,
        !state.ext_busy,
        move |s: &mut State| {
            if !on && !blocker.is_empty() {
                s.open_tool_detail(&open_name);
            }
            s.toggle_tool(&toggle_name, !on);
        },
    );
    row()
        .key(format!("tool-card-{name}"))
        .grow(1.0)
        .min_w(0.0)
        .center_y()
        .gap(9.0)
        .padding(12.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(if needs { ERROR } else { RULE }))
        .child(
            col()
                .size(26.0, 26.0)
                .center()
                .radius(CTL_R)
                .fill(color(GOLD).alpha(0.14))
                .child(glyph(tool_icon(&name), 14.0, GOLD)),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(3.0)
                .child(
                    row()
                        .gap(8.0)
                        .center_y()
                        .child(
                            label(name.as_str(), 13.0, 600.0, TEXT)
                                .key(format!("tool-open-{name}"))
                                .on_press(move |s: &mut State| s.open_tool_detail(&name)),
                        )
                        .child(label(summary.as_str(), 11.0, 500.0, ink)),
                )
                .child(label(tool.description.as_str(), 11.5, 450.0, MUTED).wrap_anywhere())
                .child(label(crate::i18n::tr(cue), 10.5, 550.0, GOLD)),
        )
        .child(control)
}

fn standard_tool_row(state: &State, tool: &ExtTool) -> El {
    let name = tool.name.clone();
    let on = state.tool_enabled(tool);
    let builtin = tool.builtin.unwrap_or(false);
    let mut facts = row().gap(8.0).center_y().child(label(
        name.as_str(),
        13.0,
        600.0,
        if !builtin && on { TEXT } else { MUTED },
    ));
    if builtin {
        facts = facts.child(skill_tag(&crate::i18n::tr("Built-in"), MUTED));
    }
    let mut body = col()
        .grow(1.0)
        .min_w(0.0)
        .gap(2.0)
        .child(facts)
        .child(label(tool.description.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
    if let Some(need) = &tool.needs {
        body = body.child(label(
            crate::i18n::fill("Needs {value}", &[("value", &need.setting)]),
            11.0,
            500.0,
            GOLD,
        ));
    }
    let control = if builtin {
        switch_control(
            &format!("tool-toggle-{name}"),
            on,
            &name,
            false,
            |_s: &mut State| {},
        )
        .help(crate::i18n::tr(
            "This tool is built in and cannot be switched here.",
        ))
    } else {
        let open_name = name.clone();
        let toggle_name = name.clone();
        let blocker = tool_blocker(state, &name);
        switch_control(
            &format!("tool-toggle-{name}"),
            on,
            &name,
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
        .w_full()
        .center_y()
        .gap(10.0)
        .px(12.0)
        .py(8.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(body)
        .child(control)
}

fn tools_list(state: &State) -> El {
    let mut page = col()
        .key("tools-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(12.0);
    let visible: Vec<&ExtTool> = state
        .ext_tools
        .iter()
        .filter(|tool| tool.mcp_server.is_none())
        .collect();
    if visible.is_empty() {
        return page.child(label(
            if state.ext_busy {
                "Loading tools..."
            } else {
                "No tools reported."
            },
            13.0,
            500.0,
            MUTED,
        ));
    }
    let find = |name: &str| visible.iter().find(|tool| tool.name == name).copied();
    let featured: Vec<&ExtTool> = CONFIGURABLE_TOOLS
        .iter()
        .filter_map(|id| find(id))
        .filter(|tool| !tool.builtin.unwrap_or(false))
        .collect();
    let mut on_count = 0usize;
    let mut total_count = 0usize;
    let mut group_rows: Vec<(&str, Vec<&ExtTool>)> = Vec::new();
    for (group, ids) in TOOL_GROUPS {
        let rows: Vec<&ExtTool> = ids
            .iter()
            .filter(|id| !CONFIGURABLE_TOOLS.contains(id))
            .filter_map(|id| find(id))
            .collect();
        if rows.is_empty() {
            continue;
        }
        for tool in &rows {
            if tool.builtin.unwrap_or(false) {
                continue;
            }
            total_count += 1;
            if state.tool_enabled(tool) && tool_blocker(state, &tool.name).is_empty() {
                on_count += 1;
            }
        }
        group_rows.push((group, rows));
    }
    let standard_total: usize = group_rows.iter().map(|(_, rows)| rows.len()).sum();
    let counter = crate::i18n::fill(
        "On {on} / {total}",
        &[
            ("on", &on_count.to_string()),
            ("total", &total_count.to_string()),
        ],
    );
    if !featured.is_empty() {
        let mut section = col()
            .key("tool-featured")
            .w_full()
            .gap(8.0)
            .child(
                row()
                    .w_full()
                    .center_y()
                    .justify_between()
                    .child(
                        col()
                            .gap(2.0)
                            .child(label(
                                format!(
                                    "{}  {}",
                                    crate::i18n::tr("Configurable tools"),
                                    featured.len()
                                ),
                                13.0,
                                600.0,
                                TEXT,
                            ))
                            .child(label(
                                crate::i18n::tr(
                                    "Click a card to configure API keys, search vendors, or assigned media models.",
                                ),
                                11.5,
                                450.0,
                                MUTED,
                            )),
                    )
                    .child(mono_label(counter.as_str(), 11.5, 500.0, MUTED)),
            );
        for chunk in featured.chunks(3) {
            let mut cards = row().w_full().gap(10.0);
            for tool in chunk {
                cards = cards.child(configurable_tool_card(state, tool));
            }
            section = section.child(cards);
        }
        page = page.child(section);
    }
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
    let chosen_rows: Vec<&ExtTool> = if active_group == "all" {
        group_rows
            .iter()
            .flat_map(|(_, rows)| rows.iter().copied())
            .collect()
    } else {
        group_rows
            .iter()
            .find(|(group, _)| *group == active_group)
            .map(|(_, rows)| rows.clone())
            .unwrap_or_default()
    };
    let visible_rows: Vec<&ExtTool> = chosen_rows
        .into_iter()
        .filter(|tool| {
            query.is_empty()
                || tool.name.to_lowercase().contains(&query)
                || tool.description.to_lowercase().contains(&query)
        })
        .collect();
    let mut chips = row()
        .key("tool-groups")
        .role("group")
        .label(crate::i18n::tr("Tools"))
        .gap(6.0)
        .child(tool_group_chip(
            "tool-group-all",
            "All",
            &standard_total.to_string(),
            active_group == "all",
            "all",
        ));
    for (group, rows) in &group_rows {
        chips = chips.child(tool_group_chip(
            &format!("tool-group-{group}"),
            tool_group_title(group),
            &rows.len().to_string(),
            active_group == *group,
            group,
        ));
    }
    let search = text_input(&state.tool_search, TextStyle::new(12.5, 450.0).lh(18.0))
        .key("tool-search")
        .label(crate::i18n::localize("Search tools".into()))
        .w(220.0)
        .h(30.0)
        .px(8.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Search tools".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.tool_search);
    let mut matrix = col()
        .key("tool-matrix")
        .w_full()
        .gap(8.0)
        .child(
            row()
                .w_full()
                .center_y()
                .justify_between()
                .child(
                    row()
                        .gap(8.0)
                        .center_y()
                        .child(label(crate::i18n::tr("All tools"), 13.0, 600.0, TEXT))
                        .child(label(
                            standard_total.to_string().as_str(),
                            11.5,
                            500.0,
                            MUTED,
                        )),
                )
                .child(if featured.is_empty() {
                    mono_label(counter.as_str(), 11.5, 500.0, MUTED)
                } else {
                    el()
                }),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(chips)
                .child(el().grow(1.0))
                .child(search),
        );
    if visible_rows.is_empty() {
        matrix = matrix.child(label("No matching tool", 12.5, 450.0, MUTED));
    } else {
        for tool in visible_rows {
            matrix = matrix.child(standard_tool_row(state, tool));
        }
    }
    page_scroll(page.child(matrix), "tools-list")
}

fn tool_picture_callout(state: &State, vendor: &str) -> Option<El> {
    let picture = state.picture_search.as_ref()?;
    if picture.ready && !picture.fallback {
        return None;
    }
    let (message, ink) = if picture.ready {
        let name = web_vendor_label(&picture.vendor).to_owned();
        (
            crate::i18n::fill(
                "Deck generation cannot use this search API's pictures. It will use {name} instead.",
                &[("name", &name)],
            ),
            GOLD,
        )
    } else if !web_vendor_serves_pictures(vendor) {
        (
            crate::i18n::tr(
                "Deck generation cannot use this search API's pictures and no Serper key is configured, so it cannot run.",
            ),
            ERROR,
        )
    } else {
        let name = web_vendor_label(vendor).to_owned();
        let template = if vendor == "serper" {
            "Deck generation has no picture search key it can use. Set the {name} key here to enable it."
        } else {
            "Deck generation has no picture search key it can use. Set the {name} key here, or a Serper key, to enable it."
        };
        (crate::i18n::fill(template, &[("name", &name)]), ERROR)
    };
    Some(
        row()
            .key("tool-picture-callout")
            .w_full()
            .gap(8.0)
            .padding(10.0)
            .radius(8.0)
            .fill(color(ink).alpha(0.12))
            .border_sides([1.0; 4], color(ink).alpha(0.5))
            .child(glyph(&icons::ALERT, 13.0, ink))
            .child(
                label(message.as_str(), 12.0, 500.0, ink)
                    .wrap_anywhere()
                    .grow(1.0)
                    .min_w(0.0),
            ),
    )
}

fn tool_web_fields(state: &State, tool_name: &str) -> El {
    let vendor = web_vendor(state, tool_name);
    let mut fields = col().key("tool-web-fields").w_full().gap(10.0);
    fields = fields.child(label(
        crate::i18n::tr(if tool_name == "web_search" {
            "Search service"
        } else {
            "Fetch service"
        }),
        12.0,
        600.0,
        MUTED,
    ));
    let mut vendors = col().key("tool-vendor-list").w_full().gap(3.0);
    for choice in web_vendor_choices(tool_name) {
        let chosen = *choice == vendor;
        let pick = (*choice).to_owned();
        let tool_owned = tool_name.to_owned();
        let label_text = web_vendor_label(choice).to_owned();
        vendors = vendors.child(
            row()
                .key(format!("tool-vendor-{choice}"))
                .role("button")
                .label(label_text.clone())
                .focusable(!state.ext_busy)
                .disabled(state.ext_busy)
                .w_full()
                .center_y()
                .gap(8.0)
                .px(8.0)
                .py(5.0)
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(el().size(6.0, 6.0).radius(3.0).fill(color(if chosen {
                    GOLD
                } else {
                    RULE
                })))
                .child(label(
                    label_text.as_str(),
                    12.5,
                    if chosen { 600.0 } else { 450.0 },
                    if chosen { TEXT } else { MUTED },
                ))
                .on_press(move |s: &mut State| s.submit_web_vendor(&tool_owned, &pick)),
        );
    }
    fields = fields.child(vendors);
    if tool_name == "web_search"
        && let Some(callout) = tool_picture_callout(state, &vendor)
    {
        fields = fields.child(callout);
    }
    let vendor_label = web_vendor_label(&vendor).to_owned();
    let key_label = crate::i18n::fill("{name} API key", &[("name", &vendor_label)]);
    let has_key = web_key_on_file(state, tool_name);
    let mut key_head =
        row()
            .gap(8.0)
            .center_y()
            .child(mono_label(key_label.as_str(), 12.0, 600.0, TEXT));
    if let Some(url) = web_vendor_url(&vendor).map(str::to_owned) {
        key_head = key_head.child(
            row()
                .key("tool-web-key-help")
                .role("button")
                .label(crate::i18n::tr("Open link"))
                .focusable(true)
                .px(5.0)
                .py(1.0)
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(label(crate::i18n::tr("Open link"), 10.5, 600.0, GOLD))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&url, tx)),
        );
    }
    fields = fields.child(key_head);
    let placeholder = if has_key {
        "Saved - paste to replace"
    } else {
        "Paste API key"
    };
    let submit_tool = tool_name.to_owned();
    let save_tool = tool_name.to_owned();
    let clear_tool = tool_name.to_owned();
    let mut key_row = row().w_full().gap(8.0).center_y().child(
        text_input(&state.web_key_input, TextStyle::new(12.5, 450.0).lh(18.0))
            .key("tool-web-key-input")
            .label(key_label.clone())
            .grow(1.0)
            .min_w(0.0)
            .h(32.0)
            .px(9.0)
            .color(color(TEXT))
            .placeholder(crate::i18n::localize(placeholder.to_owned()), color(MUTED))
            .on_edit(|s: &mut State| &mut s.web_key_input)
            .on_submit(move |s: &mut State, _| s.submit_web_key(&submit_tool, false)),
    );
    key_row = key_row.child(button(
        "tool-web-key-save",
        if has_key { "Update" } else { "Save" },
        true,
        !state.ext_busy,
        move |s: &mut State| s.submit_web_key(&save_tool, false),
    ));
    if has_key {
        key_row = key_row.child(button(
            "tool-web-key-clear",
            "Clear",
            false,
            !state.ext_busy,
            move |s: &mut State| s.submit_web_key(&clear_tool, true),
        ));
    }
    fields = fields.child(key_row);
    if !has_key && !web_borrowed_key(&state.settings_raw, &vendor).is_empty() {
        let note = crate::i18n::fill("{name} API key is already set.", &[("name", &vendor_label)]);
        fields = fields.child(label(note.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
    }
    fields
}

fn tool_role_field(state: &State, role: &str) -> El {
    let value = role_value(state, role);
    let mut field = col()
        .key("tool-role-field")
        .w_full()
        .gap(8.0)
        .child(label("Model", 12.0, 600.0, MUTED))
        .child(role_control(state, role, value.as_ref()));
    if state.role_picker.as_deref() == Some(role) {
        field = field.child(role_picker(state, role));
    }
    field
}

fn tool_detail_page(state: &State) -> El {
    let name = state.tool_detail_name.clone();
    let mut panel = col()
        .key("tool-detail-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(12.0)
        .fill(color(PAGE));
    let tool = state.ext_tools.iter().find(|tool| tool.name == name);
    let on = tool.is_some_and(|tool| state.tool_enabled(tool));
    let blocker = if on { tool_blocker(state, &name) } else { "" };
    let status_word = if !on {
        crate::i18n::tr("Off")
    } else if blocker == "key" {
        crate::i18n::tr("Needs API key")
    } else if blocker == "model" {
        crate::i18n::tr("Needs model")
    } else {
        crate::i18n::tr("Ready")
    };
    let status_ink = if !on {
        MUTED
    } else if blocker.is_empty() {
        GREEN
    } else {
        ERROR
    };
    let mut tags = row().key("tool-detail-tags").gap(6.0).center_y().child(
        row()
            .key("tool-detail-status")
            .gap(5.0)
            .center_y()
            .child(el().size(7.0, 7.0).radius(4.0).fill(color(status_ink)))
            .child(label(status_word.as_str(), 11.5, 500.0, status_ink)),
    );
    if tool.is_some_and(|tool| tool.builtin.unwrap_or(false)) {
        tags = tags.child(skill_tag(&crate::i18n::tr("Built-in"), MUTED));
    }
    let title_col = col()
        .gap(5.0)
        .min_w(0.0)
        .child(
            label(name.as_str(), FS_PAGE, 600.0, TEXT)
                .key("tool-detail-name")
                .truncate(),
        )
        .child(tags);
    let mut controls = row().gap(8.0).center_y();
    if let Some(tool) = tool {
        if tool.builtin.unwrap_or(false) {
            controls = controls.child(
                switch_control("tool-detail-switch", on, &name, false, |_s: &mut State| {}).help(
                    crate::i18n::tr("This tool is built in and cannot be switched here."),
                ),
            );
        } else {
            let toggle_name = name.clone();
            controls = controls.child(switch_control(
                "tool-detail-switch",
                on,
                &name,
                !state.ext_busy,
                move |s: &mut State| s.toggle_tool(&toggle_name, !on),
            ));
        }
    }
    controls = controls.child(icon_button(
        "tool-detail-close",
        &icons::CLOSE,
        "Close",
        false,
        true,
        State::close_tool_detail,
    ));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .gap(12.0)
            .child(title_col)
            .child(controls),
    );
    let mut body = col()
        .key("tool-detail-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(12.0);
    if let Some(tool) = tool {
        if !tool.description.is_empty() {
            body = body.child(label(tool.description.as_str(), 13.0, 500.0, TEXT).wrap_anywhere());
        }
        if let Some(need) = &tool.needs {
            body = body.child(label(
                crate::i18n::fill("Needs {value}", &[("value", &need.setting)]),
                11.5,
                500.0,
                GOLD,
            ));
        }
        if name == "web_search" || name == "web_fetch" {
            body = body.child(tool_web_fields(state, &name));
        } else if let Some(role) = tool_role_of(&name) {
            body = body.child(tool_role_field(state, role));
        }
        if let Some(status) = &state.ext_status {
            body = body.child(label(status.as_str(), 11.5, 450.0, MUTED));
        }
    } else {
        body = body.child(label("This tool is not configured.", 13.0, 500.0, MUTED));
    }
    panel = panel.child(
        body.scroll(ScrollSpec::default())
            .scroll_bar_styled(overlay_bar()),
    );
    panel.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(el().grow(1.0))
            .child(button(
                "tool-detail-done",
                "Done",
                false,
                true,
                State::close_tool_detail,
            )),
    )
}

fn config_path_label(state: &State) -> String {
    state
        .about_config_path
        .clone()
        .filter(|path| !path.trim().is_empty())
        .unwrap_or_else(|| "~/.raven/config.json".into())
}

fn prompt_button(key: &str, title: &'static str, prompt: &'static str) -> El {
    let title_local = crate::i18n::localize(title.to_owned());
    row()
        .key(key)
        .role("button")
        .label(title_local.as_str())
        .focusable(true)
        .h(32.0)
        .px(11.0)
        .gap(6.0)
        .center()
        .radius(CTL_R)
        .fill(color(GO))
        .hover_fill(color(GO_HOVER))
        .press_fill(color(GO_PRESS))
        .press_scale(0.97)
        .child(glyph(&icons::PLUS, 12.0, GO_INK))
        .child(label(title_local.as_str(), 12.5, 600.0, GO_INK))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
            let text = crate::i18n::tr(prompt);
            s.add_chat_prompt(&text);
            tx.focus("composer", true);
        })
}

fn mcp_list(state: &State) -> El {
    let mut list = col()
        .key("mcp-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(10.0);
    let connected = state
        .ext_mcp
        .iter()
        .filter(|server| mcp_status(server).0 == "Connected")
        .count();
    let path = config_path_label(state);
    let prompt = "Help me connect an MCP server. My requirements are as follows:";
    let mut meta = col().grow(1.0).min_w(0.0).gap(2.0);
    if !state.ext_mcp.is_empty() {
        meta = meta.child(label(
            crate::i18n::fill(
                "Connected {on} / {total}",
                &[
                    ("on", &connected.to_string()),
                    ("total", &state.ext_mcp.len().to_string()),
                ],
            ),
            12.5,
            600.0,
            TEXT,
        ));
    }
    meta = meta.child(
        label(
            crate::i18n::fill(
                "A server the catalogue does not list goes into tools.mcpServers in {path} by hand.",
                &[("path", &path)],
            ),
            11.0,
            450.0,
            MUTED,
        )
        .wrap_anywhere(),
    );
    list = list.child(
        row()
            .key("mcp-toolbar")
            .w_full()
            .center_y()
            .gap(10.0)
            .child(meta)
            .child(prompt_button("mcp-add", "Add MCP server", prompt)),
    );
    if state.ext_mcp.is_empty() {
        return list.child(
            col()
                .key("mcp-empty")
                .w_full()
                .gap(6.0)
                .padding(18.0)
                .radius(8.0)
                .fill(color(PANEL))
                .border_sides([1.0; 4], color(RULE))
                .child(glyph(&icons::PLUG, 22.0, MUTED))
                .child(label(
                    if state.ext_busy {
                        "Loading servers..."
                    } else {
                        "No MCP server configured"
                    },
                    13.5,
                    600.0,
                    TEXT,
                ))
                .child(
                    label(
                        "An MCP server hands Raven tools and data from outside.",
                        12.0,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                )
                .child(prompt_button("mcp-add-empty", "Add MCP server", prompt)),
        );
    }
    for server in &state.ext_mcp {
        list = list.child(mcp_row(state, server));
    }
    page_scroll(list, "mcp-list")
}

fn mcp_status(server: &McpServer) -> (&'static str, Tone) {
    if !server.enabled {
        ("Off", MUTED)
    } else if server.state == "connecting" {
        ("Connecting", GOLD)
    } else if server.auth.as_deref().is_some_and(|auth| auth != "none")
        && !server.credentialed.unwrap_or(false)
    {
        ("Needs setup", GOLD)
    } else if server.state == "connected" {
        ("Connected", GREEN)
    } else if server.state == "error" || server.state == "auth_required" {
        ("Connection failed", ERROR)
    } else {
        ("Off", MUTED)
    }
}

fn mcp_needs_credential(server: &McpServer) -> bool {
    server.auth.as_deref().is_some_and(|auth| auth != "none")
        && !server.credentialed.unwrap_or(false)
}

fn mcp_sign_in_button(state: &State, server: &McpServer, key: &str) -> El {
    let name = server.name.clone();
    let credentialed = server.credentialed.unwrap_or(false);
    let known_link = server.auth_url.is_some() || state.ext_auth_urls.contains_key(&name);
    let title = if known_link {
        "Open sign-in page"
    } else if credentialed {
        "Re-authorize"
    } else {
        "Authorize in browser"
    };
    let localized = crate::i18n::localize(title.to_owned());
    let auth_name = name;
    row()
        .key(key)
        .role("button")
        .label(localized.as_str())
        .focusable(true)
        .h(32.0)
        .px(11.0)
        .center()
        .radius(CTL_R)
        .fill(color(WASH))
        .hover_fill(color(SELECTED))
        .child(label(localized.as_str(), 12.0, 600.0, GOLD))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
            s.open_mcp_auth(&auth_name, tx);
        })
}

fn mcp_row(state: &State, server: &McpServer) -> El {
    let name = server.name.clone();
    let enabled = server.enabled;
    let needs_credential = mcp_needs_credential(server);
    let (word, ink) = mcp_status(server);
    let word_label = crate::i18n::tr(word);
    let open_name = name.clone();
    let mut facts = row()
        .gap(8.0)
        .center_y()
        .child(
            label(server.name.as_str(), 13.5, 600.0, TEXT)
                .key(format!("mcp-open-{name}"))
                .on_press(move |s: &mut State| s.open_mcp_detail(&open_name)),
        )
        .child(
            row()
                .key(format!("mcp-status-{name}"))
                .gap(5.0)
                .center_y()
                .child(el().size(7.0, 7.0).radius(4.0).fill(color(ink)))
                .child(label(word_label.as_str(), 11.0, 500.0, ink)),
        );
    if !server.transport.is_empty() {
        facts = facts.child(skill_tag(&server.transport.to_uppercase(), MUTED));
    }
    facts = facts.child(skill_tag(
        &crate::i18n::fill("{n} tools", &[("n", &server.tool_count.to_string())]),
        MUTED,
    ));
    let details_name = name.clone();
    let mut body = col().grow(1.0).min_w(0.0).gap(3.0).child(facts).child(
        row()
            .gap(8.0)
            .center_y()
            .child(label(
                if enabled { "Enabled" } else { "Disabled" },
                11.5,
                450.0,
                MUTED,
            ))
            .child(
                label(crate::i18n::tr("Details"), 11.5, 550.0, GOLD)
                    .key(format!("mcp-details-{name}"))
                    .on_press(move |s: &mut State| s.open_mcp_detail(&details_name)),
            ),
    );
    if enabled && word == "Connection failed" {
        if let Some(error) = &server.error {
            body = body.child(label(error.as_str(), 11.5, 450.0, ERROR).wrap_anywhere());
        }
    }
    let toggle_name = name.clone();
    let modal_name = name.clone();
    let control = switch_control(
        &format!("mcp-toggle-{name}"),
        enabled,
        &name,
        !state.ext_busy,
        move |s: &mut State| {
            if !enabled && needs_credential {
                s.open_mcp_detail(&modal_name);
            }
            s.toggle_mcp(&toggle_name, !enabled);
        },
    );
    row()
        .key(format!("mcp-{name}"))
        .w_full()
        .center_y()
        .gap(10.0)
        .px(12.0)
        .py(9.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            col()
                .size(26.0, 26.0)
                .center()
                .radius(CTL_R)
                .fill(color(GOLD).alpha(0.14))
                .child(glyph(&icons::PLUG, 14.0, GOLD)),
        )
        .child(body)
        .child(control)
}

fn mcp_field_card(
    state: &State,
    name: &str,
    index: usize,
    field: &crate::app::McpAuthField,
    credentialed: bool,
) -> El {
    let key = field.key.clone();
    let placeholder = if credentialed {
        "Saved - paste to replace"
    } else {
        "Paste API key"
    };
    let mut heading =
        row()
            .gap(8.0)
            .center_y()
            .child(label(field.label.as_str(), 12.0, 600.0, TEXT));
    if let Some(url) = field.help_url.clone() {
        let help_key = key.clone();
        heading = heading.child(
            row()
                .key(format!("mcp-field-help-{help_key}"))
                .role("button")
                .label(crate::i18n::tr("Open link"))
                .focusable(true)
                .px(5.0)
                .py(1.0)
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(label(crate::i18n::tr("Open link"), 10.5, 600.0, GOLD))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&url, tx)),
        );
    }
    let mut input_row = row().w_full().gap(8.0).center_y();
    if let Some(edit) = state.mcp_field_inputs.get(index) {
        let input_key = key.clone();
        input_row = input_row.child(
            text_input(edit, TextStyle::new(12.5, 450.0).lh(18.0))
                .key(format!("mcp-field-input-{input_key}"))
                .label(field.label.clone())
                .grow(1.0)
                .min_w(0.0)
                .h(32.0)
                .px(9.0)
                .color(color(TEXT))
                .placeholder(crate::i18n::localize(placeholder.to_owned()), color(MUTED))
                .on_edit(move |s: &mut State| &mut s.mcp_field_inputs[index]),
        );
    }
    let save_name = name.to_owned();
    let clear_name = name.to_owned();
    let save_key = key.clone();
    let clear_key = key.clone();
    input_row = input_row.child(button(
        &format!("mcp-field-save-{save_key}"),
        if credentialed { "Update" } else { "Save" },
        true,
        !state.ext_busy,
        move |s: &mut State| s.submit_mcp_field(&save_name, index, false),
    ));
    if credentialed {
        input_row = input_row.child(button(
            &format!("mcp-field-clear-{clear_key}"),
            "Clear",
            false,
            !state.ext_busy,
            move |s: &mut State| s.submit_mcp_field(&clear_name, index, true),
        ));
    }
    col()
        .key(format!("mcp-field-{key}"))
        .w_full()
        .gap(5.0)
        .child(heading)
        .child(input_row)
}

fn mcp_detail_page(state: &State) -> El {
    let name = state.mcp_detail_name.clone();
    let server = state
        .ext_mcp
        .iter()
        .find(|server| server.name == name)
        .cloned();
    let mut panel = col()
        .key("mcp-detail-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(12.0)
        .fill(color(PAGE));
    let (word, ink) = server.as_ref().map(mcp_status).unwrap_or(("Off", MUTED));
    let status_word = crate::i18n::tr(word);
    let mut tags = row().key("mcp-detail-tags").gap(6.0).center_y().child(
        row()
            .key("mcp-detail-status")
            .gap(5.0)
            .center_y()
            .child(el().size(7.0, 7.0).radius(4.0).fill(color(ink)))
            .child(label(status_word.as_str(), 11.5, 500.0, ink)),
    );
    if let Some(server) = server.as_ref() {
        if !server.transport.is_empty() {
            tags = tags.child(skill_tag(&server.transport.to_uppercase(), MUTED));
        }
        tags = tags.child(skill_tag(
            &crate::i18n::fill("{n} tools", &[("n", &server.tool_count.to_string())]),
            MUTED,
        ));
    }
    let title_col = col()
        .gap(5.0)
        .min_w(0.0)
        .child(
            label(name.as_str(), FS_PAGE, 600.0, TEXT)
                .key("mcp-detail-name")
                .truncate(),
        )
        .child(tags);
    let mut controls = row().gap(8.0).center_y();
    if let Some(server) = server.as_ref() {
        let toggle_name = name.clone();
        let enabled = server.enabled;
        controls = controls.child(switch_control(
            "mcp-detail-switch",
            enabled,
            &name,
            !state.ext_busy,
            move |s: &mut State| s.toggle_mcp(&toggle_name, !enabled),
        ));
    }
    controls = controls.child(icon_button(
        "mcp-detail-close",
        &icons::CLOSE,
        "Close",
        false,
        true,
        State::close_mcp_detail,
    ));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .gap(12.0)
            .child(title_col)
            .child(controls),
    );
    let mut body = col()
        .key("mcp-detail-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(10.0);
    if let Some(server) = server.as_ref() {
        let failed = server.enabled && word == "Connection failed";
        if failed || (state.ext_busy && server.error.is_some()) {
            let retry_name = name.clone();
            body = body.child(
                row()
                    .key("mcp-detail-error")
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .padding(10.0)
                    .radius(8.0)
                    .fill(color(ERROR).alpha(0.12))
                    .border_sides([1.0; 4], color(ERROR).alpha(0.5))
                    .child(
                        label(
                            server.error.as_deref().unwrap_or(status_word.as_str()),
                            12.0,
                            500.0,
                            ERROR,
                        )
                        .wrap_anywhere()
                        .grow(1.0)
                        .min_w(0.0),
                    )
                    .child(button(
                        "mcp-detail-retry",
                        "Reconnect",
                        false,
                        !state.ext_busy,
                        move |s: &mut State| s.retry_mcp(&retry_name),
                    )),
            );
        }
        let auth = server.auth.as_deref().unwrap_or("none");
        if auth == "oauth" {
            let mut auth_row = row()
                .key("mcp-detail-auth-row")
                .w_full()
                .center_y()
                .gap(8.0);
            if server.credentialed.unwrap_or(false) {
                let revoke_name = name.clone();
                auth_row = auth_row
                    .child(skill_tag(&crate::i18n::tr("Authorized"), GREEN))
                    .child(mcp_sign_in_button(state, server, "mcp-detail-reauth"))
                    .child(button(
                        "mcp-detail-revoke",
                        "Revoke",
                        false,
                        !state.ext_busy,
                        move |s: &mut State| s.revoke_mcp_auth(&revoke_name),
                    ));
            } else {
                auth_row = auth_row.child(mcp_sign_in_button(state, server, "mcp-detail-auth"));
            }
            body = body.child(auth_row);
        } else if auth == "none" || auth.is_empty() {
            body = body.child(label("This server takes no credential", 12.0, 450.0, MUTED));
        } else if let Some(detail) = state.mcp_detail.as_ref() {
            if detail.fields.is_empty() {
                let note = if detail.known {
                    crate::i18n::tr("This server takes no credential")
                } else {
                    crate::i18n::tr("The catalogue names no credential field for this server")
                };
                body = body.child(label(note, 12.0, 450.0, MUTED).wrap_anywhere());
            } else {
                for (index, field) in detail.fields.iter().enumerate() {
                    body = body.child(mcp_field_card(
                        state,
                        &name,
                        index,
                        field,
                        server.credentialed.unwrap_or(false),
                    ));
                }
            }
        } else if state.mcp_detail_busy {
            body = body.child(label(
                crate::i18n::tr("Loading MCP server..."),
                12.0,
                450.0,
                MUTED,
            ));
        }
        if let Some(detail) = state.mcp_detail.as_ref() {
            let mut facts = col().key("mcp-detail-facts").w_full().gap(6.0).mt(4.0);
            if let Some(address) = detail
                .address
                .as_deref()
                .filter(|address| !address.is_empty())
            {
                facts = facts.child(
                    row()
                        .w_full()
                        .gap(10.0)
                        .center_y()
                        .child(label("Address", 11.5, 600.0, MUTED).w(80.0))
                        .child(
                            label(address.to_owned(), 12.0, 450.0, TEXT)
                                .grow(1.0)
                                .min_w(0.0)
                                .wrap_anywhere(),
                        ),
                );
            }
            facts = facts.child(
                row()
                    .w_full()
                    .gap(10.0)
                    .center_y()
                    .child(label("Tools", 11.5, 600.0, MUTED).w(80.0))
                    .child(label(
                        crate::i18n::fill("{n} tools", &[("n", &server.tool_count.to_string())])
                            .as_str(),
                        12.0,
                        500.0,
                        TEXT,
                    )),
            );
            if !detail.tools.is_empty() {
                facts = facts.child(
                    label(detail.tools.join(", ").as_str(), 11.5, 450.0, MUTED).wrap_anywhere(),
                );
            }
            body = body.child(facts);
        } else if state.mcp_detail_busy && (auth == "oauth" || auth == "none" || auth.is_empty()) {
            body = body.child(label(
                crate::i18n::tr("Loading MCP server..."),
                12.0,
                450.0,
                MUTED,
            ));
        }
    } else {
        body = body.child(label("This server is not configured.", 13.0, 500.0, MUTED));
    }
    if let Some(status) = &state.ext_status {
        body = body.child(label(status.as_str(), 11.5, 450.0, MUTED));
    }
    panel = panel.child(
        body.scroll(ScrollSpec::default())
            .scroll_bar_styled(overlay_bar()),
    );
    panel.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(el().grow(1.0))
            .child(button(
                "mcp-detail-done",
                "Done",
                false,
                true,
                State::close_mcp_detail,
            )),
    )
}

/// What a package's own state says about it: the word its row carries.
fn package_chip(package: &AgentPluginRow) -> (&'static str, Tone) {
    if package.mcp.allowed != package.mcp.live {
        return ("needs restart", GOLD);
    }
    if !package.problems.is_empty() || !package.mcp.problems.is_empty() {
        return ("Has problems", ERROR);
    }
    if !package.skills.is_empty() && !package.skills_imported {
        return ("Skills not imported", GOLD);
    }
    ("Ready", GREEN)
}

/// What one of a package's servers is doing.
fn package_server_state(server: &AgentPluginServer) -> (&'static str, Tone) {
    match server.state.as_str() {
        "connected" => ("connected", GREEN),
        "connecting" => ("connecting", GOLD),
        "error" | "auth_required" => ("failed", ERROR),
        "off" => ("not started", MUTED),
        _ => ("not connected yet", MUTED),
    }
}

/// The command that imports a package's skills on the host.
fn package_import_command(source: &str) -> String {
    if source.contains(char::is_whitespace) {
        format!("raven agent-plugins import \"{source}\"")
    } else {
        format!("raven agent-plugins import {source}")
    }
}

fn plugins_list(state: &State) -> El {
    let mut list = col()
        .key("plugins-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(10.0);
    let path = config_path_label(state);
    let mut meta = col().grow(1.0).min_w(0.0).gap(2.0);
    if !state.ext_packages.is_empty() {
        meta = meta.child(label(
            crate::i18n::fill(
                "{n} packages",
                &[("n", &state.ext_packages.len().to_string())],
            ),
            12.5,
            600.0,
            TEXT,
        ));
    }
    meta = meta.child(
        label(
            crate::i18n::fill(
                "Packages are read from agentPlugins.packages in {path}.",
                &[("path", &path)],
            ),
            11.0,
            450.0,
            MUTED,
        )
        .wrap_anywhere(),
    );
    list = list.child(
        row()
            .key("plugins-toolbar")
            .w_full()
            .center_y()
            .gap(10.0)
            .child(meta),
    );
    if state.ext_packages.is_empty() {
        let mut empty = col()
            .key("plugins-empty")
            .w_full()
            .gap(6.0)
            .padding(18.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(glyph(&icons::PLUGINS, 22.0, MUTED))
            .child(label(
                if state.ext_packages_busy {
                    "Loading packages..."
                } else {
                    "No Agent Plugin package found"
                },
                13.5,
                600.0,
                TEXT,
            ));
        if !state.ext_packages_busy {
            empty = empty.child(
                label(
                    crate::i18n::tr(
                        "Packages that follow the Agent Plugins format bring skills and MCP servers. List a package's folder in agentPlugins.packages to see it here.",
                    ),
                    12.0,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            );
        }
        list = list.child(empty);
    } else {
        for package in &state.ext_packages {
            list = list.child(plugin_row(state, package));
        }
    }
    if !state.ext_package_problems.is_empty() {
        list = list.child(label(
            "Paths that hold no usable package",
            12.5,
            600.0,
            TEXT,
        ));
        for problem in &state.ext_package_problems {
            list = list.child(
                row()
                    .w_full()
                    .gap(6.0)
                    .child(glyph(&icons::ALERT, 13.0, ERROR))
                    .child(
                        label(
                            format!("{}: {}", problem.path, problem.reason),
                            11.5,
                            450.0,
                            ERROR,
                        )
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                    ),
            );
        }
    }
    page_scroll(list, "plugins-list")
}

fn plugin_row(state: &State, package: &AgentPluginRow) -> El {
    let name = package.name.clone();
    let open_name = name.clone();
    let (chip, chip_ink) = package_chip(package);
    let chip_label = crate::i18n::tr(chip);
    let mut facts = row().gap(8.0).center_y().child(
        label(package.name.as_str(), 13.5, 600.0, TEXT)
            .key(format!("plugin-open-{name}"))
            .on_press(move |s: &mut State| s.open_plugin_detail(&open_name)),
    );
    if !package.version.is_empty() {
        facts = facts.child(skill_tag(&package.version, MUTED));
    }
    facts = facts.child(skill_tag(&chip_label, chip_ink));
    let mut body = col().grow(1.0).min_w(0.0).gap(3.0).child(facts);
    if !package.description.is_empty() {
        body = body.child(label(package.description.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
    }
    let skills = crate::i18n::fill(
        if package.skills_imported {
            "{n}, imported"
        } else {
            "{n}, not imported"
        },
        &[("n", &package.skills.len().to_string())],
    );
    body = body.child(label(
        format!("{}: {}", crate::i18n::tr("Skills"), skills),
        11.5,
        450.0,
        MUTED,
    ));
    for server in &package.mcp.servers {
        let (word, ink) = package_server_state(server);
        let word_label = crate::i18n::tr(word);
        body = body.child(
            row()
                .gap(8.0)
                .center_y()
                .child(el().size(6.0, 6.0).radius(3.0).fill(color(ink)))
                .child(label(server.name.as_str(), 11.5, 450.0, TEXT))
                .child(label(word_label.as_str(), 11.0, 500.0, ink)),
        );
    }
    if !package.skills.is_empty() && !package.skills_imported {
        let command = package_import_command(&package.source);
        let copy_command = command.clone();
        body = body.child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(
                        crate::i18n::tr("To use its skills, run this on the Raven host:"),
                        11.5,
                        500.0,
                        GOLD,
                    )
                    .grow(1.0)
                    .min_w(0.0),
                )
                .child(
                    row()
                        .key(format!("plugin-copy-import-{name}"))
                        .role("button")
                        .label(crate::i18n::tr("Copy"))
                        .focusable(true)
                        .px(6.0)
                        .py(1.0)
                        .radius(4.0)
                        .hover_fill(color(WASH))
                        .child(label(crate::i18n::tr("Copy"), 10.0, 600.0, GOLD))
                        .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
                            let text = copy_command.clone();
                            tx.copy_then(
                                text,
                                move |s: &mut State,
                                      res: Result<(), rune::CopyError>,
                                      _tx: &mut rune::Tx| {
                                    if res.is_ok() {
                                        s.ext_status = Some("Copied the import command.".into());
                                    }
                                },
                            );
                        }),
                ),
        );
        body = body.child(label(command.as_str(), 11.5, 450.0, TEXT));
    }
    let details_name = name.clone();
    let mut actions = row().gap(8.0).center_y();
    if !package.mcp.servers.is_empty() || package.mcp.allowed {
        let switch_name = name.clone();
        let allowed = package.mcp.allowed;
        let switch_label = format!("{name} {}", crate::i18n::tr("Start its MCP servers"));
        actions = actions.child(switch_control(
            &format!("plugin-mcp-{name}"),
            allowed,
            &switch_label,
            !state.ext_packages_busy,
            move |s: &mut State| s.set_package_mcp(&switch_name, !allowed),
        ));
    } else {
        actions = actions.child(label(package.source.as_str(), 11.0, 450.0, MUTED));
    }
    actions = actions.child(
        label(crate::i18n::tr("Details"), 11.0, 550.0, GOLD)
            .key(format!("plugin-details-{name}"))
            .on_press(move |s: &mut State| s.open_plugin_detail(&details_name)),
    );
    row()
        .key(format!("plugin-{name}"))
        .w_full()
        .center_y()
        .gap(10.0)
        .px(12.0)
        .py(9.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            col()
                .size(26.0, 26.0)
                .center()
                .radius(CTL_R)
                .fill(color(GOLD).alpha(0.14))
                .child(glyph(&icons::PLUGINS, 14.0, GOLD)),
        )
        .child(body)
        .child(actions)
}

fn plugin_detail_note(key: &str, text: &str, ink: Tone) -> El {
    row()
        .key(key)
        .w_full()
        .gap(8.0)
        .padding(9.0)
        .radius(8.0)
        .fill(color(ink).alpha(0.12))
        .border_sides([1.0; 4], color(ink).alpha(0.5))
        .child(glyph(&icons::INFO, 13.0, ink))
        .child(
            label(text.to_owned(), 11.5, 500.0, ink)
                .wrap_anywhere()
                .grow(1.0)
                .min_w(0.0),
        )
}

fn plugin_detail_page(state: &State) -> El {
    let name = state.plugin_detail_name.clone();
    let package = state
        .ext_packages
        .iter()
        .find(|package| package.name == name);
    let mut panel = col()
        .key("plugin-detail-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(12.0)
        .fill(color(PAGE));
    let (chip, chip_ink) = package.map(package_chip).unwrap_or(("Ready", GREEN));
    let mut tags = row().key("plugin-detail-tags").gap(6.0).center_y();
    if let Some(package) = package {
        if !package.version.is_empty() {
            tags = tags.child(skill_tag(&package.version, MUTED));
        }
        tags = tags.child(skill_tag(&crate::i18n::tr(chip), chip_ink));
    }
    let title_col = col()
        .gap(5.0)
        .min_w(0.0)
        .child(
            label(name.as_str(), FS_PAGE, 600.0, TEXT)
                .key("plugin-detail-name")
                .truncate(),
        )
        .child(tags);
    let controls = row().gap(8.0).center_y().child(icon_button(
        "plugin-detail-close",
        &icons::CLOSE,
        "Close",
        false,
        true,
        State::close_plugin_detail,
    ));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .gap(12.0)
            .child(title_col)
            .child(controls),
    );
    let mut body = col()
        .key("plugin-detail-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(10.0);
    if let Some(package) = package {
        if !package.description.is_empty() {
            body =
                body.child(label(package.description.as_str(), 13.0, 500.0, TEXT).wrap_anywhere());
        }
        for (index, note) in package.notes.iter().enumerate() {
            body = body.child(plugin_detail_note(
                &format!("plugin-detail-note-{index}"),
                note,
                MUTED,
            ));
        }
        for (index, problem) in package
            .problems
            .iter()
            .chain(package.mcp.problems.iter())
            .enumerate()
        {
            body = body.child(plugin_detail_note(
                &format!("plugin-detail-problem-{index}"),
                problem,
                ERROR,
            ));
        }
        let switchable = !package.mcp.servers.is_empty() || package.mcp.allowed;
        if switchable {
            let switch_name = name.clone();
            let allowed = package.mcp.allowed;
            let switch_label = format!("{name} {}", crate::i18n::tr("Start its MCP servers"));
            body = body.child(
                row()
                    .key("plugin-detail-switch-row")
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
                            .child(label("Start its MCP servers", 12.5, 600.0, TEXT))
                            .child(label("Applies after Raven restarts.", 11.0, 450.0, MUTED)),
                    )
                    .child(switch_control(
                        "plugin-detail-switch",
                        allowed,
                        &switch_label,
                        !state.ext_packages_busy,
                        move |s: &mut State| s.set_package_mcp(&switch_name, !allowed),
                    )),
            );
        }
        let mut facts = col().key("plugin-detail-facts").w_full().gap(6.0).mt(2.0);
        facts = facts.child(
            row()
                .w_full()
                .gap(10.0)
                .center_y()
                .child(label("Source", 11.5, 600.0, MUTED).w(90.0))
                .child(
                    label(package.source.as_str(), 11.5, 450.0, TEXT)
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                ),
        );
        let skills_line = crate::i18n::fill(
            if package.skills_imported {
                "{n}, imported"
            } else {
                "{n}, not imported"
            },
            &[("n", &package.skills.len().to_string())],
        );
        let skills_col = col().grow(1.0).min_w(0.0).gap(2.0).child(label(
            skills_line.as_str(),
            12.0,
            500.0,
            TEXT,
        ));
        let skills_col = if package.skills.is_empty() {
            skills_col
        } else {
            skills_col.child(
                label(package.skills.join(", ").as_str(), 11.5, 450.0, MUTED).wrap_anywhere(),
            )
        };
        facts = facts.child(
            row()
                .w_full()
                .gap(10.0)
                .center_y()
                .child(label("Skills", 11.5, 600.0, MUTED).w(90.0))
                .child(skills_col),
        );
        for server in &package.mcp.servers {
            let (word, ink) = package_server_state(server);
            let word_label = crate::i18n::tr(word);
            let mut server_col = col().grow(1.0).min_w(0.0).gap(2.0).child(
                row()
                    .gap(6.0)
                    .center_y()
                    .child(el().size(7.0, 7.0).radius(4.0).fill(color(ink)))
                    .child(label(server.name.as_str(), 11.5, 500.0, TEXT).truncate())
                    .child(label(word_label.as_str(), 11.0, 500.0, ink)),
            );
            if let Some(error) = server.error.as_deref().filter(|error| !error.is_empty()) {
                server_col = server_col.child(label(error, 11.0, 450.0, ERROR).wrap_anywhere());
            }
            facts = facts.child(
                row()
                    .w_full()
                    .gap(10.0)
                    .center_y()
                    .child(label("MCP server", 11.5, 600.0, MUTED).w(90.0))
                    .child(server_col),
            );
        }
        body = body.child(facts);
        if !package.skills.is_empty() && !package.skills_imported {
            let command = package_import_command(&package.source);
            let copy_command = command.clone();
            body = body.child(
                col()
                    .key("plugin-detail-cli")
                    .w_full()
                    .gap(5.0)
                    .padding(10.0)
                    .radius(8.0)
                    .fill(color(PANEL))
                    .border_sides([1.0; 4], color(RULE))
                    .child(label(
                        crate::i18n::tr("To use its skills, run this on the Raven host:"),
                        11.5,
                        500.0,
                        GOLD,
                    ))
                    .child(
                        row()
                            .w_full()
                            .center_y()
                            .gap(8.0)
                            .child(
                                label(command.as_str(), 11.5, 450.0, TEXT)
                                    .grow(1.0)
                                    .min_w(0.0)
                                    .wrap_anywhere(),
                            )
                            .child(
                                row()
                                    .key("plugin-detail-copy")
                                    .role("button")
                                    .label(crate::i18n::tr("Copy"))
                                    .focusable(true)
                                    .px(7.0)
                                    .py(2.0)
                                    .radius(5.0)
                                    .fill(color(WASH))
                                    .hover_fill(color(SELECTED))
                                    .child(label(crate::i18n::tr("Copy"), 11.0, 600.0, GOLD))
                                    .on_press(move |_s: &mut State, tx: &mut rune::Tx| {
                                        let text = copy_command.clone();
                                        tx.copy_then(text, move |s: &mut State, res: Result<(), rune::CopyError>, _tx: &mut rune::Tx| {
                                            if res.is_ok() {
                                                s.ext_status =
                                                    Some("Copied the import command.".into());
                                            }
                                        });
                                    }),
                            ),
                    ),
            );
        }
    } else {
        body = body.child(label("This package is not installed.", 13.0, 500.0, MUTED));
    }
    if let Some(status) = &state.ext_status {
        body = body.child(label(status.as_str(), 11.5, 450.0, MUTED));
    }
    panel = panel.child(
        body.scroll(ScrollSpec::default())
            .scroll_bar_styled(overlay_bar()),
    );
    panel.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(el().grow(1.0))
            .child(button(
                "plugin-detail-done",
                "Done",
                false,
                true,
                State::close_plugin_detail,
            )),
    )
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
    for app in apps {
        let name = (*app).to_owned();
        let taken = name.clone();
        let file = path.to_owned();
        let chosen = current.as_deref() == Some(name.as_str());
        menu = menu.child(
            row()
                .key(format!(
                    "open-with-{}",
                    name.to_lowercase().replace(' ', "-")
                ))
                .role("button")
                .label(name.as_str())
                .focusable(true)
                .w_full()
                .gap(6.0)
                .h(20.0)
                .px(4.5)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(label(name.as_str(), 10.5, 600.0, MUTED))
                .child(if chosen {
                    label("Current", 10.0, 500.0, GOLD)
                } else {
                    col()
                })
                .on_press(move |s: &mut State| s.open_file_with(file.clone(), taken.clone())),
        );
    }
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
                    .w_full()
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
                    children
                        .ml(14.0)
                        .pl(8.0)
                        .border_sides([0.0, 0.0, 0.0, 1.0], color(FAINT).alpha(0.35)),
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
        Some(app) => crate::i18n::fill("Open in {app}", &[("app", app.as_str())]),
        None => crate::i18n::localize("Open in default app".into()),
    }
}

/// The name the host's file manager has, so the button that shows a file
/// there says what it will do.
fn reveal_label(platform: &str) -> &'static str {
    match platform {
        "mac" => "Reveal in Finder",
        "windows" => "Show in File Explorer",
        _ => "Show in file manager",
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
        "This file is not text.".to_owned()
    } else {
        crate::i18n::fill("{kind} file", &[("kind", upper.as_str())])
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
        .child(label("This file is not text.", 13.5, 600.0, TEXT))
        .child(label(kind.as_str(), 12.0, 450.0, MUTED))
        .child(label(
            "Hand it to an application on the host to read it.",
            12.0,
            450.0,
            MUTED,
        ))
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
mod workspace_tests {
    use super::{
        JSON_NODE_BUDGET, JsonKey, JsonLeafKind, JsonNode, JsonNodeValue, csv_rows, is_code,
        is_markdown, is_spreadsheet, json_node_open, json_tree, looks_binary,
    };

    #[test]
    fn a_markdown_file_is_read_as_prose() {
        assert!(is_markdown("/work/raven/notes.md"));
        assert!(is_markdown("/work/raven/notes.markdown"));
        assert!(is_markdown("notes.mdx"));
        assert!(!is_markdown("/work/raven/notes.txt"));
        assert!(!is_markdown("/work/raven/README"));
        assert!(!is_markdown("/work/v1.2/notes"));
    }

    #[test]
    fn a_code_file_is_read_as_its_lines() {
        assert!(is_code("/work/raven/main.rs"));
        assert!(is_code("/work/raven/checks.sh"));
        assert!(!is_code("/work/raven/notes.md"));
        assert!(!is_code("/work/raven/README"));
    }

    fn field_names(node: &JsonNode) -> Vec<String> {
        let JsonNodeValue::Container { entries, .. } = &node.value else {
            panic!("expected a container");
        };
        entries
            .iter()
            .map(|entry| match &entry.key {
                Some(JsonKey::Field(name)) => name.clone(),
                Some(JsonKey::Index(index)) => format!("[{index}]"),
                None => "root".into(),
            })
            .collect()
    }

    fn leaf(node: &JsonNode) -> (String, JsonLeafKind) {
        let JsonNodeValue::Leaf { text, kind } = &node.value else {
            panic!("expected a leaf");
        };
        (text.clone(), *kind)
    }

    #[test]
    fn a_json_file_is_read_as_its_tree() {
        let tree = json_tree("{\"name\": \"notes.md\", \"tags\": [\"unit\"], \"ready\": true}")
            .expect("the file parses");
        assert_eq!(field_names(&tree), vec!["name", "ready", "tags"]);
        let JsonNodeValue::Container { entries, .. } = &tree.value else {
            panic!("the root is a container");
        };
        assert_eq!(
            leaf(&entries[0]),
            ("\"notes.md\"".to_string(), JsonLeafKind::Str)
        );
        assert_eq!(leaf(&entries[1]), ("true".to_string(), JsonLeafKind::Bool));
        let tags = &entries[2];
        assert_eq!(field_names(tags), vec!["[0]"]);
        let JsonNodeValue::Container {
            array,
            entries: items,
            capped,
        } = &tags.value
        else {
            panic!("tags is an array");
        };
        assert!(array);
        assert!(!capped);
        assert_eq!(leaf(&items[0]), ("\"unit\"".to_string(), JsonLeafKind::Str));
        assert!(json_tree("not a json file").is_none());
    }

    #[test]
    fn the_first_two_levels_open_and_a_reader_can_flip_any_node() {
        assert!(json_node_open(0, false));
        assert!(json_node_open(1, false));
        assert!(!json_node_open(2, false));
        assert!(!json_node_open(0, true));
        assert!(!json_node_open(1, true));
        assert!(json_node_open(2, true));
    }

    #[test]
    fn a_machine_dumped_json_stops_at_the_node_budget() {
        let values: Vec<String> = (0..JSON_NODE_BUDGET + 100)
            .map(|index| index.to_string())
            .collect();
        let content = format!("[{}]", values.join(","));
        let tree = json_tree(&content).expect("the file parses");
        let JsonNodeValue::Container {
            entries, capped, ..
        } = &tree.value
        else {
            panic!("the root is an array");
        };
        assert_eq!(entries.len(), JSON_NODE_BUDGET - 1);
        assert!(capped);
        let oversized = format!("[{}]", "1".repeat(2 * 1024 * 1024 + 1));
        assert!(json_tree(&oversized).is_none());
    }

    #[test]
    fn a_spreadsheet_is_read_as_its_rows() {
        assert!(is_spreadsheet("/work/raven/release.csv"));
        assert!(is_spreadsheet("/work/raven/release.tsv"));
        assert!(!is_spreadsheet("/work/raven/notes.md"));
        let rows = csv_rows("/work/raven/release.csv", "name,size\nnotes.md,1284\n");
        assert_eq!(
            rows,
            vec![
                vec!["name".to_string(), "size".to_string()],
                vec!["notes.md".to_string(), "1284".to_string()],
            ]
        );
        let rows = csv_rows("/work/raven/release.tsv", "name\tsize\nnotes.md\t1284\n");
        assert_eq!(rows[1], vec!["notes.md".to_string(), "1284".to_string()]);
    }

    #[test]
    fn a_file_that_is_not_text_says_so() {
        assert!(looks_binary("a\0b"));
        assert!(looks_binary("\u{fffd}\u{fffd}ab"));
        assert!(!looks_binary("plain text"));
    }
}

#[cfg(test)]
mod diff_tests {
    use super::{DiffKind, diff_rows};

    #[test]
    fn a_diff_numbers_its_lines_on_both_sides() {
        let rows = diff_rows("--- notes.md\n+++ notes.md\n@@ -3,2 +3,2 @@\n keep\n-old\n+new\n");
        assert_eq!(rows.len(), 4);
        assert_eq!(rows[0].kind, DiffKind::Header);
        assert_eq!(rows[0].text, "@@ -3,2 +3,2 @@");
        assert_eq!(rows[1].kind, DiffKind::Context);
        assert_eq!(rows[1].text, "keep");
        assert_eq!(rows[1].old_no, Some(3));
        assert_eq!(rows[1].new_no, Some(3));
        assert_eq!(rows[2].kind, DiffKind::Removed);
        assert_eq!(rows[2].text, "old");
        assert_eq!(rows[2].old_no, Some(4));
        assert_eq!(rows[2].new_no, None);
        assert_eq!(rows[3].kind, DiffKind::Added);
        assert_eq!(rows[3].text, "new");
        assert_eq!(rows[3].old_no, None);
        assert_eq!(rows[3].new_no, Some(4));
    }

    #[test]
    fn the_file_header_is_not_a_change() {
        let rows = diff_rows("--- notes.md\n+++ notes.md\n@@ -1,1 +1,1 @@\n-old\n+new\n");
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0].kind, DiffKind::Header);
        assert_eq!(rows[1].kind, DiffKind::Removed);
        assert_eq!(rows[2].kind, DiffKind::Added);
    }

    #[test]
    fn a_removed_line_that_reads_like_a_header_is_still_a_change() {
        let rows = diff_rows("@@ -1,3 +1,3 @@\n--- note\n+++ note\n keep\n");
        assert_eq!(rows.len(), 4);
        assert_eq!(rows[1].kind, DiffKind::Removed);
        assert_eq!(rows[1].text, "-- note");
        assert_eq!(rows[2].kind, DiffKind::Added);
        assert_eq!(rows[2].text, "++ note");
    }
}

/// The header of a preview: the path of the file, and the actions that
/// act on it.
fn preview_header(state: &State, path: &str) -> El {
    let reveal = path.to_owned();
    let open = path.to_owned();
    let copy = path.to_owned();
    let rendered = is_markdown(path) || is_json(path) || crate::app::is_html_path(path);
    let apps = state.open_with_apps();
    let open_label = open_title(state, path);
    // The path takes a line of its own: the actions are wide, and a row that
    // held both left the path too short to read.
    col()
        .w_full()
        .gap(6.0)
        .child(mono_label(path, 12.5, 600.0, TEXT).w_full().truncate())
        .child(
            row()
                .w_full()
                .gap(8.0)
                .flex_wrap()
                .center_y()
                .child(if rendered {
                    caption_button(
                        "workspace-source",
                        if state.file_source {
                            "Show rendered"
                        } else {
                            "Show source"
                        },
                        true,
                        State::toggle_file_source,
                    )
                } else {
                    col()
                })
                .child(
                    if state.preview_page.is_none() && cfg!(target_arch = "wasm32") {
                        let target = path.to_owned();
                        caption_button(
                            "workspace-new-tab",
                            "Open in a new tab",
                            true,
                            move |s: &mut State| s.open_preview_tab(&target),
                        )
                    } else {
                        col()
                    },
                )
                .child(caption_button_tx(
                    "workspace-copy",
                    "Copy path",
                    state.can_switch(),
                    move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&copy, tx),
                ))
                .child(caption_button(
                    "workspace-reveal",
                    reveal_label(&state.host_platform),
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
                        "Open with...",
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
    col()
        .key("workspace-render-failed")
        .w_full()
        .gap(8.0)
        .padding(12.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label(
            crate::i18n::localize("This file could not be rendered as a PDF.".into()).as_str(),
            13.0,
            600.0,
            TEXT,
        ))
        .child(
            label(
                crate::i18n::localize(detail.to_owned()).as_str(),
                12.0,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        )
        .child(button(
            "workspace-render-open",
            open_label.as_str(),
            false,
            state.can_switch(),
            move |s: &mut State| s.open_file(open.clone()),
        ))
}

/// A PDF or Office document, drawn one page at a time by the gateway.
fn workspace_page_preview(state: &State, path: &str) -> El {
    let head = preview_header(state, path);
    let body = if state.workspace_page_gone {
        label(
            crate::i18n::localize("That file is no longer there.".into()).as_str(),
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
        if let Some(count) = state.workspace_page_count
            && count > 1
        {
            let page = state.workspace_page_number.max(1);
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
        pane = pane.child(
            el().key("workspace-page-image")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .pixels_fit(pixels, SurfaceFit::Fit),
        );
        pane
    } else {
        let message = if state.workspace_page_busy {
            "Rendering as PDF..."
        } else {
            "Reading..."
        };
        label(
            crate::i18n::localize(message.into()).as_str(),
            13.0,
            500.0,
            MUTED,
        )
        .key("workspace-page-busy")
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
fn preview_window_page(state: &State) -> El {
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
    panel = panel.child(workspace_preview(state));
    if let Some(status) = &state.workspace_status {
        panel =
            panel.child(label(status.as_str(), 12.0, 500.0, MUTED).key("preview-window-status"));
    }
    panel
}

/// The preview of the file the reader picked: a picture drawn, a file read
/// in the way its kind is read, and nothing yet when no file is picked.
fn workspace_preview(state: &State) -> El {
    if let Some(path) = state.workspace_page_path.as_deref() {
        return workspace_page_preview(state, path);
    }
    if let Some(path) = state.workspace_image.as_deref() {
        let head = preview_header(state, path);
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
                .child(label(
                    "This picture could not be drawn here.",
                    13.0,
                    500.0,
                    MUTED,
                )),
        };
    }
    if let Some(path) = &state.workspace_read_path {
        let pane = col()
            .grow(1.0)
            .min_w(0.0)
            .gap(8.0)
            .child(mono_label(path, 12.5, 600.0, TEXT).w_full().truncate());
        if state.workspace_busy {
            return pane.child(label("Reading...", 13.0, 500.0, MUTED).key("workspace-reading"));
        }
        let retry = path.clone();
        return pane
            .child(
                label("Could not read this file.", 13.0, 500.0, MUTED).key("workspace-read-error"),
            )
            .child(caption_button(
                "workspace-read-retry",
                "Retry",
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
                .child(preview_header(state, path));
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
        None => col().w_full().grow(1.0).center().child(label(
            if state.workspace_busy {
                "Reading..."
            } else {
                "Select a file to preview"
            },
            13.0,
            500.0,
            MUTED,
        )),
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
/// lists them.
fn workspace_changes(state: &State, list_h: f32) -> El {
    let mut list = col()
        .key("workspace-changes")
        .w_full()
        .max_h(list_h)
        .scroll(ScrollSpec::default())
        .gap(2.0);
    if state.desk_changes.is_empty() {
        return list.child(label(
            "No files changed in this session yet.",
            12.0,
            450.0,
            MUTED,
        ));
    }
    // The changes of the turn being read come first, and the ones of the
    // turns before it follow, the way the web client groups them.
    let now: Vec<&DeskChange> = state
        .desk_changes
        .iter()
        .filter(|change| change.turn == state.turn_index)
        .collect();
    let earlier: Vec<&DeskChange> = state
        .desk_changes
        .iter()
        .filter(|change| change.turn != state.turn_index)
        .collect();
    if !now.is_empty() {
        list = list.child(label("This turn", 11.5, 650.0, GOLD).key("workspace-changes-now"));
        for change in now {
            list = list.child(workspace_change_row(change, state));
        }
    }
    if !earlier.is_empty() {
        list =
            list.child(label("Earlier turns", 11.5, 650.0, MUTED).key("workspace-changes-earlier"));
        for change in earlier {
            list = list.child(workspace_change_row(change, state));
        }
    }
    list
}

/// One changed file: the mark of its kind, its path, and the lines it added
/// and removed.
fn workspace_change_row(change: &DeskChange, state: &State) -> El {
    let path = change.path.clone();
    let selected = state.workspace_change.as_deref() == Some(path.as_str());
    row()
        .key(format!("workspace-change-{path}"))
        .role("button")
        .label(path.as_str())
        .w_full()
        .center_y()
        .gap(8.0)
        .px(8.0)
        .py(6.0)
        .radius(6.0)
        .fill(if selected {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            label(change_glyph(change.kind.as_str()), 11.0, 650.0, GOLD).help(
                crate::i18n::localize(change_mark(change.kind.as_str()).1.into()),
            ),
        )
        .child(
            mono_label(path.as_str(), 12.0, 500.0, TEXT)
                .grow(1.0)
                .truncate(),
        )
        .child(label(
            format!("+{} -{}", change.added, change.deleted),
            11.0,
            450.0,
            MUTED,
        ))
        .on_press(move |s: &mut State| s.workspace_open_change(&path))
}

/// The mark a change wears, and what it says: the four kinds of change
/// the web client tells apart.
fn change_mark(kind: &str) -> (&'static str, &'static str) {
    match kind {
        "delete" => ("D", "Deleted"),
        "add" => ("A", "New file"),
        "write" => ("W", "Whole file written"),
        _ => ("M", "Edited in place"),
    }
}

/// The mark a change wears.
fn change_glyph(kind: &str) -> &'static str {
    change_mark(kind).0
}

/// The diff of the change the reader picked.
fn workspace_change_view(state: &State) -> El {
    let Some(path) = state.workspace_change.clone() else {
        return col().w_full().grow(1.0).center().child(label(
            "Select a change to read its diff.",
            13.0,
            500.0,
            MUTED,
        ));
    };
    let Some(change) = state.desk_changes.iter().find(|change| change.path == path) else {
        return col().w_full().grow(1.0).center().child(label(
            "This change is not in the record.",
            13.0,
            500.0,
            MUTED,
        ));
    };
    col()
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .gap(6.0)
        .child(change_header(state, path.as_str()))
        .child(
            col()
                .key("workspace-diff")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .child(diff_body(&change.diff, 400)),
        )
}

/// The header of a change: the path it sits at, and the actions that act
/// on it.
fn change_header(state: &State, path: &str) -> El {
    let copy = path.to_owned();
    let reveal = path.to_owned();
    let open = path.to_owned();
    let show = path.to_owned();
    let apps = state.open_with_apps();
    let open_label = open_title(state, path);
    // The path takes a line of its own: the actions are wide, and a row that
    // held both pushed the last of them off the pane, out of reach.
    col()
        .w_full()
        .gap(6.0)
        .child(mono_label(path, 12.5, 600.0, TEXT).w_full().truncate())
        .child(
            row()
                .w_full()
                .gap(8.0)
                .flex_wrap()
                .center_y()
                .child(button_tx(
                    "workspace-change-copy",
                    "Copy path",
                    false,
                    state.can_switch(),
                    move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&copy, tx),
                ))
                .child(button(
                    "workspace-change-reveal",
                    reveal_label(&state.host_platform),
                    false,
                    state.can_switch(),
                    move |s: &mut State| s.reveal_file(reveal.clone()),
                ))
                .child(button(
                    "workspace-change-open",
                    open_label.as_str(),
                    false,
                    state.can_switch(),
                    move |s: &mut State| s.open_file(open.clone()),
                ))
                .child(caption_button(
                    "workspace-change-file",
                    "Show file",
                    true,
                    move |s: &mut State| s.workspace_show_file(&show),
                ))
                .child(if apps.is_empty() {
                    col()
                } else {
                    caption_button(
                        "workspace-change-open-with",
                        "Open with...",
                        true,
                        State::toggle_open_with_menu,
                    )
                }),
        )
}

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
        (workspace_file_list(state, list_h), workspace_preview(state))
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
            .child(el().w_full().h(1.0).fill(color(RULE)))
            .child(preview),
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
        crate::i18n::localize("just now".into())
    } else if minutes < 60 {
        crate::i18n::fill("{n}m ago", &[("n", &minutes.to_string())])
    } else if minutes < 60 * 24 {
        crate::i18n::fill("{n}h ago", &[("n", &(minutes / 60).to_string())])
    } else {
        crate::i18n::fill("{n}d ago", &[("n", &(minutes / (60 * 24)).to_string())])
    }
}

/// A card's state and how long it has held: needs you 2m ago, running 1m 5s,
/// completed in 4m 0s, idle 3h ago.
fn task_words(card: &TaskBoardCard, now_ms: i64) -> (String, Tone) {
    match card.category.as_str() {
        "needs_you" => (
            crate::i18n::shared_fill(
                "gui.tasks.page.foot_needs_you",
                &[("t", &tasks_since(card.updated_at, now_ms))],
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
                &[("t", &tasks_since(card.updated_at, now_ms))],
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

/// A card's type as its mark: amber needs the owner, moss still runs or is
/// idle, grey is done.
fn task_mark(card: &TaskBoardCard) -> (El, Tone) {
    let ink = match card.category.as_str() {
        "needs_you" => GOLD,
        "running" => GREEN,
        "idle" => GREEN,
        _ => MUTED,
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
    format!("{events} \u{b7} {sub_agents}")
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
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(glyph(icon, 11.0, MUTED))
        .help(name.to_owned());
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
    control = control.child(label(word, 11.5, 600.0, TEXT));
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
        panel = panel.child(task_card_thread(state, card));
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
        panel = panel.child(task_card_thread(state, card));
    }
    panel
}

/// The card unfolded: the events of its group in time order, the questions
/// the last of them waits on each with the button that sets that one aside,
/// and the group's own writes: completed or reopened, ignored, answered.
fn task_card_thread(state: &State, card: &TaskBoardCard) -> El {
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
        thread = thread.child(
            col()
                .key(format!("task-step-{}-{}", card.group_id, step.id))
                .role("button")
                .label(step.title.as_str())
                .focusable(true)
                .w_full()
                .gap(2.0)
                .px(4.0)
                .py(3.0)
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(label(step.title.as_str(), 12.0, 600.0, TEXT).wrap_anywhere())
                .child(label(step.summary.as_str(), 11.0, 450.0, MUTED).wrap_anywhere())
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.reveal_task_step(&reveal_session, &reveal_group, &reveal_step, tx)
                }),
        );
        if !asks {
            continue;
        }
        for (number, question) in step.questions.iter().enumerate() {
            let session = card.session_key.clone();
            let group_id = card.group_id.clone();
            let step_id = step.id.clone();
            let question = question.clone();
            let name = crate::i18n::shared_fill(
                "gui.tasks.board.ignore_question",
                &[("n", &(number + 1).to_string())],
            );
            thread = thread.child(
                row()
                    .key(format!("task-question-{}-{}", card.group_id, number))
                    .w_full()
                    .gap(8.0)
                    .center_y()
                    .child(
                        label(question.as_str(), 11.5, 450.0, TEXT)
                            .grow(1.0)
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
        actions = actions.child(task_action_button(
            &format!("task-answer-{}-{}", card.session_key, card.group_id),
            None,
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

/// One delegated task of the conversation: what it is, where it stands, and
/// the button that stops it while it still runs.
fn task_row_card(row: &TaskRow) -> El {
    let ink = match row.status.as_str() {
        "running" => GREEN,
        "failed" | "error" => ERROR,
        "completed" => MUTED,
        _ => GOLD,
    };
    let title = row
        .task_summary
        .clone()
        .filter(|summary| !summary.is_empty())
        .unwrap_or_else(|| row.id.clone());
    let mut meta = row.kind.clone();
    if let Some(agent) = row.agent.as_ref().filter(|agent| !agent.is_empty()) {
        meta.push_str(&format!(" \u{b7} {agent}"));
    }
    meta.push_str(&format!(" \u{b7} {}", row.status));
    let duration = task_duration(row);
    if !duration.is_empty() {
        meta.push_str(&format!(" \u{b7} {duration}"));
    }
    let mut head = col()
        .w_full()
        .gap(2.0)
        .child(label(title.as_str(), 13.0, 600.0, TEXT).wrap_anywhere())
        .child(label(meta.as_str(), 11.5, 450.0, ink).wrap_anywhere());
    if !row.nodes.is_empty() {
        // A task that delegated steps opens into the board of them.
        let id = row.id.clone();
        head = head
            .key(format!("task-open-{id}"))
            .role("button")
            .label(title.as_str())
            .focusable(true)
            .on_press(move |s: &mut State| s.open_task_fork(&id));
    }
    let mut panel = col()
        .key(format!("task-row-{}", row.id))
        .w_full()
        .gap(4.0)
        .padding(10.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(head);
    if row.status == "running" {
        let held = row.clone();
        panel = panel.child(caption_button(
            &format!("task-stop-{}", row.id),
            "Stop",
            true,
            move |s: &mut State| s.stop_task(&held),
        ));
    }
    panel
}

/// The work of the open conversation: every task it delegated, and the
/// button that stops the ones still running.
fn task_rows_list(state: &State) -> El {
    let mut list = col()
        .key("task-rows")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(6.0);
    if state.task_rows.is_empty() {
        return list.child(label(
            "This conversation has delegated no work.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    for row in &state.task_rows {
        list = list.child(task_row_card(row));
    }
    page_scroll(list, "task-rows")
}

const FORK_NODE_W: f32 = 196.0;
const FORK_NODE_H: f32 = 78.0;
const FORK_GAP_X: f32 = 74.0;
const FORK_GAP_Y: f32 = 22.0;
/// The room above the first step, where the frame of a lane is named.
const FORK_TOP: f32 = 30.0;
/// The room to the left of the first step, where a lane's frame begins.
const FORK_LEFT: f32 = 10.0;
/// The room a lane's frame keeps around the steps it holds.
const FORK_LANE_PAD: f32 = 10.0;
/// The room a lane's name takes above the steps it holds.
const FORK_LANE_HEAD: f32 = 18.0;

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

/// The size the board of a task's steps takes on its own: as many columns
/// as it has layers, as many rows as the busiest layer has steps.
fn task_fork_size(task: &TaskRow) -> [f32; 2] {
    let placements = crate::app::task_layers(&task.nodes);
    let layers = placements
        .iter()
        .map(|place| place.layer)
        .max()
        .unwrap_or(0)
        + 1;
    let rows = placements.iter().map(|place| place.row).max().unwrap_or(0) + 1;
    [
        FORK_LEFT + layers as f32 * (FORK_NODE_W + FORK_GAP_X) + FORK_LANE_PAD,
        FORK_TOP + rows as f32 * (FORK_NODE_H + FORK_GAP_Y),
    ]
}

/// Where one step sits on the board.
fn fork_at(placements: &[crate::app::DagPlacement], name: &str) -> Option<(f32, f32)> {
    placements
        .iter()
        .find(|place| place.node == name)
        .map(|place| {
            (
                FORK_LEFT + place.layer as f32 * (FORK_NODE_W + FORK_GAP_X),
                FORK_TOP + place.row as f32 * (FORK_NODE_H + FORK_GAP_Y),
            )
        })
}

/// The steps that share one handle share one conversation, and so one lane
/// of the board. A lane needs more than one step to be worth a frame.
fn task_fork_lanes(
    task: &TaskRow,
    placements: &[crate::app::DagPlacement],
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
            .filter_map(|member| fork_at(placements, &member.node_id))
            .collect();
        if points.len() < 2 {
            continue;
        }
        let min_x = points.iter().map(|point| point.0).fold(f32::MAX, f32::min);
        let min_y = points.iter().map(|point| point.1).fold(f32::MAX, f32::min);
        let max_x = points.iter().map(|point| point.0).fold(f32::MIN, f32::max);
        let max_y = points.iter().map(|point| point.1).fold(f32::MIN, f32::max);
        let x = min_x - FORK_LANE_PAD;
        let y = min_y - FORK_LANE_PAD - FORK_LANE_HEAD;
        let w = max_x + FORK_NODE_W + FORK_LANE_PAD - x;
        let h = max_y + FORK_NODE_H + FORK_LANE_PAD - y;
        lanes.push((template.replace("{instance}", &instance), x, y, w, h));
    }
    lanes
}

/// The board of a task's steps: the steps in the layers they belong to, the
/// lines that say which step waits for which, and a frame around the steps
/// that share one handle.
fn task_fork_graph(task: &TaskRow) -> El {
    let placements = crate::app::task_layers(&task.nodes);
    let [width, height] = task_fork_size(task);
    let mut area = col().key("task-fork-graph").w(width).h(height);
    // The frames of the lanes first, so the lines and the steps sit on them.
    for (name, x, y, w, h) in task_fork_lanes(task, &placements) {
        let frame = rune::Shape::new().stroke(
            vec![[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]],
            1.0,
            color(RULE),
        );
        area = area.child(el().absolute(x, y).w(w).h(h).shape(frame));
        area = area.child(label(name.as_str(), 9.5, 600.0, MUTED).absolute(x + 6.0, y + 7.0));
    }
    // The lines next, so the steps sit on top of them.
    let mut shape = rune::Shape::new();
    for node in &task.nodes {
        let Some((x, y)) = fork_at(&placements, &node.node_id) else {
            continue;
        };
        for dep in &node.depends_on {
            let Some((from_x, from_y)) = fork_at(&placements, dep) else {
                continue;
            };
            let from = [from_x + FORK_NODE_W, from_y + FORK_NODE_H / 2.0];
            let to = [x, y + FORK_NODE_H / 2.0];
            shape = shape.stroke(edge_points(from, to), 1.5, color(RULE));
        }
    }
    area = area.child(el().absolute(0.0, 0.0).w(width).h(height).shape(shape));
    for node in &task.nodes {
        let Some((x, y)) = fork_at(&placements, &node.node_id) else {
            continue;
        };
        area = area.child(task_fork_card(task, node).absolute(x, y));
    }
    area
}

/// One step of the board: what it was asked to do, the agent that ran it,
/// the state it ended in and how long it took. Pressing it reads the step
/// in the run's own page.
fn task_fork_card(task: &TaskRow, node: &TaskNode) -> El {
    let ink = dag_state_ink(&node.status);
    let title = node
        .node_summary
        .clone()
        .filter(|summary| !summary.is_empty())
        .unwrap_or_else(|| node.node_id.clone());
    let mut who = node.agent.clone();
    if let Some(instance) = node.instance.as_ref().filter(|one| !one.is_empty()) {
        who.push_str(&format!(" @{instance}"));
    }
    let duration = step_duration(node);
    let state_word = task_state_word(&node.status);
    let run = task.id.clone();
    let name = node.node_id.clone();
    col()
        .key(format!("task-step-{}", node.node_id))
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .w(FORK_NODE_W)
        .h(FORK_NODE_H)
        .px(9.0)
        .gap(4.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .on_press(move |s: &mut State| {
            s.open_dag_run(&run);
            s.open_dag_node(&run, &name);
        })
        .child(
            row()
                .w_full()
                .gap(6.0)
                .child(match node.status.as_str() {
                    "completed" => glyph(&icons::TICK_02, 12.0, ink),
                    "running" => spinner(12.0, ink),
                    _ => el().size(6.0, 6.0).radius(3.0).fill(color(ink)),
                })
                .child(
                    label(title.as_str(), 11.5, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(state_word.as_str(), 10.0, 600.0, ink)),
        )
        .child(
            row()
                .w_full()
                .gap(6.0)
                .child(label(who.as_str(), 10.5, 450.0, MUTED).grow(1.0).truncate())
                .child(mono_label(duration.as_str(), 10.0, 450.0, MUTED)),
        )
}

/// The steps of one delegated task, on a board of their own: the way the
/// web client draws a task's steps.
fn task_fork_view(state: &State, task: &TaskRow, cx: &mut Cx<State>) -> El {
    let title = task
        .task_summary
        .clone()
        .filter(|summary| !summary.is_empty())
        .unwrap_or_else(|| task.id.clone());
    let steps = task.nodes.len();
    let pane = cx.layout_size("task-fork-canvas").unwrap_or([620.0, 320.0]);
    col()
        .key("task-fork")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(10.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(caption_button(
                    "task-fork-back",
                    "Back",
                    true,
                    State::close_task_fork,
                ))
                .child(
                    label(title.as_str(), 14.0, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(
                    crate::i18n::fill("Steps: {number}", &[("number", &steps.to_string())])
                        .as_str(),
                    11.5,
                    450.0,
                    MUTED,
                )),
        )
        .child(
            col().h(320.0).child(
                rune_kit::Canvas::new(
                    |s: &mut State| &mut s.task_zoom,
                    task_fork_size(task),
                    task_fork_graph(task),
                )
                .key("task-fork-canvas")
                .label(crate::i18n::localize("Task steps".into()))
                .build(&state.task_zoom, pane),
            ),
        )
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
    let head_name = format!("{word} {count}");
    let ink = match category {
        "needs_you" => GOLD,
        "running" => GREEN,
        "idle" => GREEN,
        _ => MUTED,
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
        let name = format!("{word} {count}");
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
    let head_name = format!("{word} {count}");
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
    let head_name = format!("{word} {count}");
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
    let title = shared_word("gui.page.tasks_board", "Task Board");
    let groups_label = crate::i18n::localize("Groups".into());
    let tasks_label = crate::i18n::localize("Tasks".into());
    panel = panel.child(page_bar(
        title.as_str(),
        vec![
            segmented_control(
                "tasks-view-tabs",
                vec![
                    segmented_tab(
                        "tasks-view-groups",
                        groups_label.as_str(),
                        state.tasks_view == TasksView::Groups,
                        Some(&icons::TASKS),
                        |s| s.set_tasks_view(TasksView::Groups),
                    ),
                    segmented_tab(
                        "tasks-view-tasks",
                        tasks_label.as_str(),
                        state.tasks_view == TasksView::Tasks,
                        Some(&icons::LIST_VIEW),
                        |s| s.set_tasks_view(TasksView::Tasks),
                    ),
                ],
            )
            .role("tablist"),
        ],
        "tasks-close",
        State::close_tasks,
    ));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    if state.board_is_updating() {
        panel = panel.child(board_updating_label());
    }
    if state.tasks_view == TasksView::Tasks {
        let forked = state
            .task_fork
            .as_ref()
            .and_then(|id| state.task_rows.iter().find(|row| &row.id == id));
        if let Some(row) = forked {
            panel = panel.child(task_fork_view(state, row, cx));
            return panel;
        }
        panel = panel.child(task_rows_list(state));
        if let Some(status) = &state.boards_status {
            panel = panel.child(label(status.as_str(), 12.5, 500.0, MUTED));
        }
        return panel;
    }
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
    panel = panel.child(
        row()
            .key("tasks-toolbar")
            .w_full()
            .center_y()
            .justify_between()
            .gap(10.0)
            .child(picker)
            .child(right),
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
        return panel.child(label(
            if state.boards_busy {
                "Loading task boards..."
            } else {
                "No task boards loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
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
            let mut board = if cx.window_size().0 <= BOARD_COMPACT {
                col()
            } else {
                row()
            }
            .key("task-board")
            .w_full()
            .gap(14.0);
            for category in task_board_columns(state.tasks_show_completed) {
                board = board.child(task_board_column(state, category, &visible));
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

/// The colour a node's state wears: the ones that finished are green, the
/// ones that broke are red, and the rest are dim.
fn dag_state_ink(status: &str) -> Tone {
    match status {
        "completed" => GREEN,
        "running" => GOLD,
        "failed" | "cancelled" | "interrupted" | "exception" => ERROR,
        _ => MUTED,
    }
}

const DAG_NODE_W: f32 = 196.0;
const DAG_NODE_H: f32 = 54.0;
const DAG_GAP_X: f32 = 74.0;
const DAG_GAP_Y: f32 = 22.0;

/// The size the graph of a run takes on its own: as many columns as it
/// has layers, as many rows as the busiest layer has nodes.
fn dag_graph_size(snapshot: &DagRunSnapshot) -> [f32; 2] {
    let placements = crate::app::dag_layers(&snapshot.files);
    let layers = placements
        .iter()
        .map(|place| place.layer)
        .max()
        .unwrap_or(0)
        + 1;
    let rows = placements.iter().map(|place| place.row).max().unwrap_or(0) + 1;
    [
        layers as f32 * (DAG_NODE_W + DAG_GAP_X),
        rows as f32 * (DAG_NODE_H + DAG_GAP_Y),
    ]
}

/// The graph of a run: its nodes in the layers they belong to, and the lines
/// that say which node waits for which.
fn dag_graph(run_id: &str, snapshot: &DagRunSnapshot) -> El {
    let placements = crate::app::dag_layers(&snapshot.files);
    let [width, height] = dag_graph_size(snapshot);
    let at = |name: &str| -> Option<(f32, f32)> {
        placements
            .iter()
            .find(|place| place.node == name)
            .map(|place| {
                (
                    place.layer as f32 * (DAG_NODE_W + DAG_GAP_X),
                    place.row as f32 * (DAG_NODE_H + DAG_GAP_Y),
                )
            })
    };
    // The lines first, so the nodes sit on top of them.
    let mut shape = rune::Shape::new();
    for node in &snapshot.files {
        let Some((x, y)) = at(&node.node) else {
            continue;
        };
        for dep in &node.depends_on {
            let Some((from_x, from_y)) = at(dep) else {
                continue;
            };
            let from = [from_x + DAG_NODE_W, from_y + DAG_NODE_H / 2.0];
            let to = [x, y + DAG_NODE_H / 2.0];
            shape = shape.stroke(edge_points(from, to), 1.5, color(RULE));
        }
    }
    let mut area = col().key("dag-graph").w(width).h(height);
    area = area.child(el().absolute(0.0, 0.0).w(width).h(height).shape(shape));
    for node in &snapshot.files {
        let Some((x, y)) = at(&node.node) else {
            continue;
        };
        area = area.child(dag_graph_card(run_id, node).absolute(x, y));
    }
    area
}

/// One node of the graph: the name it ran under, the state it ended in and
/// the agent that ran it. Pressing it reads the node in full.
fn dag_graph_card(run_id: &str, node: &DagSnapshotNode) -> El {
    let ink = dag_state_ink(&node.status);
    let name = node.node.clone();
    let run = run_id.to_owned();
    row()
        .key(format!("dag-graph-node-{}", node.node))
        .role("button")
        .label(node.node.as_str())
        .focusable(true)
        .w(DAG_NODE_W)
        .h(DAG_NODE_H)
        .px(9.0)
        .gap(8.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .on_press(move |s: &mut State| s.open_dag_node(&run, &name))
        .child(el().size(6.0, 6.0).radius(3.0).fill(color(ink)))
        .child(
            col()
                .grow(1.0)
                .gap(2.0)
                .child(label(node.node.as_str(), 11.5, 600.0, TEXT).truncate())
                .child(label(node.subagent.as_str(), 10.5, 450.0, MUTED).truncate()),
        )
}

/// The points of the curve between two nodes: the line leaves the first card
/// and arrives at the second, bending between them.
fn edge_points(from: [f32; 2], to: [f32; 2]) -> Vec<[f32; 2]> {
    let reach = (to[0] - from[0]) * 0.45;
    let first = [from[0] + reach, from[1]];
    let second = [to[0] - reach, to[1]];
    (0..=14)
        .map(|step| {
            let t = step as f32 / 14.0;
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

fn dag_node_row(state: &State, run_id: &str, node: &DagSnapshotNode) -> El {
    let ink = dag_state_ink(&node.status);
    let opened = state
        .dag_node
        .as_ref()
        .is_some_and(|detail| detail.node == node.node);
    let name = node.node.clone();
    let run = run_id.to_owned();
    let mut panel = col()
        .w_full()
        .padding(9.0)
        .gap(3.0)
        .radius(CTL_R)
        .fill(color(if opened { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(el().size(6.0, 6.0).radius(3.0).fill(color(ink)))
                .child(
                    label(node.node.as_str(), 12.5, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(node.status.as_str(), 11.0, 600.0, ink))
                .child(caption_button(
                    &format!("dag-node-open-{}", node.node),
                    if opened { "Hide" } else { "Read" },
                    !state.dag_node_busy,
                    move |s: &mut State| {
                        if opened {
                            s.dag_node = None;
                        } else {
                            s.open_dag_node(&run, &name);
                        }
                    },
                )),
        );
    if !node.subagent.is_empty() {
        panel = panel.child(label(node.subagent.as_str(), 11.0, 450.0, MUTED).truncate());
    }
    if let Some(summary) = &node.node_summary {
        panel = panel.child(label(summary.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
    }
    if let Some(error) = &node.error {
        panel = panel.child(label(error.as_str(), 11.5, 450.0, ERROR).wrap_anywhere());
    }
    panel
}

fn dag_run_row(state: &State, run: &DagRunRow) -> El {
    let selected = state.dag_selected.as_deref() == Some(run.id.as_str());
    let id = run.id.clone();
    let ink = if run.status == "running" {
        GOLD
    } else if run.status == "completed" {
        GREEN
    } else if run.status == "failed" {
        ERROR
    } else {
        RULE
    };
    let mut item = row()
        .key(format!("dag-run-{}", run.id))
        .role("button")
        .label(run.id.as_str())
        .focusable(true)
        .h(44.0)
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
        .child(el().size(6.0, 6.0).radius(3.0).fill(color(ink)))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(
                    label(
                        run.task_summary.as_deref().unwrap_or(run.id.as_str()),
                        12.5,
                        500.0,
                        if selected { TEXT } else { MUTED },
                    )
                    .truncate(),
                )
                .child(label(run.status.as_str(), 10.5, 450.0, MUTED)),
        );
    item = item.on_press(move |s: &mut State| s.select_dag(&id));
    item
}

/// One node of the graph, read in full: what it was asked, what it did
/// and what it answered.
fn dag_node_detail_view(state: &State) -> El {
    let detail = col()
        .key("dag-node-detail")
        .grow(1.25)
        .min_w(0.0)
        .min_h(0.0)
        .gap(6.0)
        .padding(10.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE));
    let Some(node) = &state.dag_node else {
        return detail.child(label("Loading...", 12.0, 450.0, MUTED));
    };
    let heading = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .child(
            label(node.node.as_str(), 14.0, 600.0, TEXT)
                .grow(1.0)
                .truncate(),
        )
        .child(label(
            node.status.as_deref().unwrap_or(""),
            11.0,
            500.0,
            MUTED,
        ))
        .child(icon_button(
            "dag-node-close",
            &icons::CLOSE,
            "Hide details",
            false,
            true,
            |s: &mut State| s.dag_node = None,
        ));
    let mut panel = col()
        .key("dag-node-content")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(6.0);
    if let Some(error) = &node.error {
        panel = panel.child(
            label(error.as_str(), 11.5, 450.0, ERROR)
                .key("dag-node-error")
                .wrap_anywhere(),
        );
    }
    if let Some(prompt) = &node.prompt {
        panel = panel.child(
            col()
                .key("dag-node-prompt")
                .gap(3.0)
                .child(label("What it was asked", 11.0, 500.0, MUTED))
                .child(
                    text(prompt.as_str())
                        .color(color(TEXT))
                        .font(TextStyle::new(11.5, 450.0).lh(17.0))
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
    }
    if let Some(output) = &node.output {
        panel = panel.child(
            col()
                .key("dag-node-output")
                .gap(3.0)
                .child(label("What it answered", 11.0, 500.0, MUTED))
                .child(
                    text(output.as_str())
                        .color(color(TEXT))
                        .font(TextStyle::new(11.5, 450.0).lh(17.0))
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
    }
    if node.output_truncated {
        panel = panel.child(
            label("The answer was cut short.", 10.5, 450.0, MUTED).key("dag-node-truncated"),
        );
    }
    for (index, message) in node.messages.iter().enumerate() {
        panel = panel.child(
            col()
                .key(format!("dag-node-message-{index}"))
                .gap(2.0)
                .child(label(message.role.as_str(), 10.5, 500.0, MUTED))
                .child(label(message.text.as_str(), 11.5, 450.0, TEXT).wrap_anywhere()),
        );
    }
    detail.child(heading).child(panel)
}

fn dag_summary(snapshot: &DagRunSnapshot) -> String {
    let summary = &snapshot.summary;
    let interrupted = snapshot
        .files
        .iter()
        .filter(|node| node.status == "interrupted")
        .count();
    let mut text = crate::i18n::fill(
        if summary.total == 1 {
            "1 node: {completed} completed / {failed} failed / {skipped} skipped / {cancelled} cancelled"
        } else {
            "{total} nodes: {completed} completed / {failed} failed / {skipped} skipped / {cancelled} cancelled"
        },
        &[
            ("total", &summary.total.to_string()),
            ("completed", &summary.completed.to_string()),
            ("failed", &summary.failed.to_string()),
            ("skipped", &summary.skipped.to_string()),
            ("cancelled", &summary.cancelled.to_string()),
        ],
    );
    if interrupted > 0 {
        text.push_str(&crate::i18n::fill(
            " / {count} interrupted",
            &[("count", &interrupted.to_string())],
        ));
    }
    text
}

fn dag_run_state(finalized: bool, status: Option<&str>) -> (&'static str, bool) {
    // An interrupted run can leave an unfinalized manifest on disk.
    match status {
        Some("cancelled" | "interrupted") => ("Stopped", false),
        Some("failed") => ("Failed", false),
        Some("completed") => ("Finalized", false),
        _ if finalized => ("Finalized", false),
        _ => ("Running", true),
    }
}

fn dag_page(state: &State, cx: &mut Cx<State>) -> El {
    let (width, height) = cx.window_size();
    let stacked = width <= SPLIT_COMPACT;
    let compact = stacked || height < 620.0;
    let rail_width = (width * 0.25).clamp(180.0, 340.0);
    let mut panel = col()
        .key("dag-page")
        .w_full()
        .h_full()
        .padding(if compact { 16.0 } else { 28.0 })
        .gap(if compact { 8.0 } else { 14.0 })
        .fill(color(PAGE));
    panel = panel.child(page_bar("DAG", Vec::new(), "dag-close", State::close_dag));
    if let Some(error) = &state.error {
        panel = panel.child(
            label(error, 13.0, 500.0, ERROR)
                .wrap_anywhere()
                .max_lines(2),
        );
    }
    if state.selected.is_none() {
        return panel.child(label(
            "Open a session to see its DAG runs.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    let Some(runs) = &state.dag_runs else {
        return panel.child(label(
            if state.dag_busy {
                "Loading DAG runs..."
            } else {
                "No DAG runs loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    panel = panel.child(label(
        crate::i18n::fill("{count} DAG runs", &[("count", &runs.len().to_string())]),
        12.0,
        500.0,
        MUTED,
    ));
    let mut list = col()
        .key("dag-runs")
        .w(rail_width)
        .h_full()
        .scroll(ScrollSpec::default())
        .gap(4.0);
    if runs.is_empty() {
        list = list.child(label("No DAG runs in this session.", 12.0, 450.0, MUTED));
    }
    for run in runs {
        list = list.child(dag_run_row(state, run));
    }
    let detail = match &state.dag_snapshot {
        Some(snapshot) => {
            let status = runs
                .iter()
                .find(|run| run.id == snapshot.run_id)
                .map(|run| run.status.as_str());
            let (phase, running) = dag_run_state(snapshot.finalized, status);
            let mut heading = row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(
                    label(
                        snapshot.task_summary.as_deref().unwrap_or(&snapshot.run_id),
                        15.0,
                        620.0,
                        TEXT,
                    )
                    .grow(1.0)
                    .truncate(),
                )
                .child(label(
                    phase,
                    12.0,
                    500.0,
                    if running { GOLD } else { MUTED },
                ));
            if running {
                heading = heading.child(button(
                    "dag-interrupt",
                    "Interrupt",
                    false,
                    !state.dag_busy,
                    State::interrupt_dag,
                ));
            }
            let mut detail = col()
                .grow(1.0)
                .min_w(0.0)
                .h_full()
                .gap(8.0)
                .child(heading)
                .child(label(dag_summary(snapshot), 11.5, 450.0, MUTED).wrap_anywhere());
            // The shape of the graph, before the nodes one by one. It is
            // read in a pane of its own, so a reader can pan it and go
            // closer to it, the way the web client does.
            let pane = cx.layout_size("dag-canvas").unwrap_or([620.0, 320.0]);
            detail = detail.child(
                col().grow(1.0).min_h(0.0).max_h(320.0).child(
                    rune_kit::Canvas::new(
                        |s: &mut State| &mut s.dag_zoom,
                        dag_graph_size(snapshot),
                        dag_graph(snapshot.run_id.as_str(), snapshot),
                    )
                    .key("dag-canvas")
                    .label(crate::i18n::localize("Task graph".into()))
                    .build(&state.dag_zoom, pane),
                ),
            );
            let mut nodes = col()
                .key("dag-nodes")
                .min_w(0.0)
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .gap(5.0);
            for node in &snapshot.files {
                nodes = nodes.child(dag_node_row(state, snapshot.run_id.as_str(), node));
            }
            let mut inspector = if stacked { col() } else { row() }
                .w_full()
                .grow(if stacked { 2.0 } else { 1.6 })
                .min_h(0.0)
                .gap(10.0)
                .child(nodes);
            if state.dag_node.is_some() || state.dag_node_busy {
                inspector = inspector.child(dag_node_detail_view(state));
            }
            detail = detail.child(inspector);
            if let Some(status) = &state.dag_status {
                detail = detail.child(label(status.as_str(), 12.0, 450.0, MUTED).truncate());
            }
            detail
        }
        None => col().grow(1.0).center().child(label(
            if state.dag_snapshot_busy {
                "Loading run..."
            } else if let Some(status) = &state.dag_status {
                status.as_str()
            } else {
                "Select a DAG run"
            },
            13.0,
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
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(label(subject, 12.5, 550.0, if selected { TEXT } else { MUTED }).truncate())
                .child(label(sub, 11.0, 450.0, MUTED).truncate()),
        )
        .child(mono_label(when.as_str(), 10.5, 450.0, MUTED));
    row = row.on_press(move |s: &mut State| s.select_memory(&id));
    row
}

/// A memory's timestamp as the web client words it: the month and day, then
/// the clock; a stamp that does not read stays as it came.
fn memory_when(iso: &str) -> String {
    let Some(when) = crate::clock::parse(iso) else {
        return iso.to_owned();
    };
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

/// The memory page's source switch: the backends this install can read, with
/// the one the page reads marked and the rest offered only when installed.
/// What the picked memory is: the scores it carries as percentages and
/// bands, where it came from, and its text as prose.
fn memory_detail(item: &MemoryItem) -> El {
    let mut detail = col()
        .key("memory-detail")
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .gap(10.0);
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
    let mut meta = vec![memory_kind_label(&item.kind).to_owned()];
    if let Some(when) = item.timestamp.as_deref().filter(|value| !value.is_empty()) {
        meta.push(memory_when(when));
    }
    detail = detail
        .child(label(name, 16.0, 620.0, TEXT).wrap_anywhere())
        .child(label(meta.join(" \u{b7} ").as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
    if let Some(session) = item.session_id.as_deref().filter(|value| !value.is_empty()) {
        let caption = crate::i18n::localize("Session".into());
        detail = detail.child(
            label(
                format!("{caption} \u{b7} {session}").as_str(),
                11.0,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    let scores: Vec<(&str, f64)> = [
        ("Confidence", item.confidence),
        ("Maturity", item.maturity_score),
        ("Quality", item.quality_score),
    ]
    .into_iter()
    .filter_map(|(caption, value)| value.map(|value| (caption, value)))
    .collect();
    if !scores.is_empty() {
        let mut strip = row().key("memory-scores").w_full().gap(18.0).flex_wrap();
        for (caption, value) in scores {
            strip = strip.child(memory_score(caption, value));
        }
        detail = detail.child(strip);
    }
    let mut sections: Vec<(&str, &str)> = Vec::new();
    if item.kind == "agent_case" {
        if !item.body.trim().is_empty() {
            sections.push(("Approach", item.body.as_str()));
        }
        if !item.key_insight.trim().is_empty() {
            sections.push(("Key insight", item.key_insight.as_str()));
        }
    } else {
        let text = if !item.body.trim().is_empty() {
            item.body.as_str()
        } else {
            item.summary.as_str()
        };
        if !text.trim().is_empty() {
            sections.push(("Detail", text));
        }
    }
    if !sections.is_empty() {
        let kit = raven_kit(light_mode());
        let mut body = col()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(10.0)
            .scroll(ScrollSpec::default());
        for (caption, text) in sections {
            body = body.child(
                col()
                    .w_full()
                    .gap(3.0)
                    .child(label(caption, 11.0, 600.0, MUTED))
                    .child(
                        Markdown::new(text)
                            .selectable(true)
                            .wrap_code(true)
                            .render(&prose(&kit)),
                    ),
            );
        }
        detail = detail.child(page_scroll(body, "memory-body"));
    }
    detail
}

/// One score a memory carries: its name, the share as a percentage, and the
/// word the share bands it in.
fn memory_score(caption: &str, value: f64) -> El {
    let share = score_share(value);
    let pct = format!("{}%", (share * 100.0).round() as i64);
    let (band, ink) = score_band(share);
    col()
        .gap(1.0)
        .child(label(caption, 10.5, 600.0, MUTED))
        .child(mono_label(pct.as_str(), 16.0, 650.0, TEXT))
        .child(label(band, 10.5, 550.0, ink))
}

/// The share a score names: a 0..1 fraction, or a 0..100 percentage.
fn score_share(value: f64) -> f64 {
    if value > 1.0 { value / 100.0 } else { value }
}

/// The word a share is banded in, and the ink it wears.
fn score_band(share: f64) -> (&'static str, Tone) {
    if share >= 0.8 {
        ("High", GREEN)
    } else if share >= 0.5 {
        ("Medium", GOLD)
    } else {
        ("Low", MUTED)
    }
}

/// A profile's engine-shaped values, one line each: a millisecond stamp
/// reads as a date and the rest as text.
fn memory_profile_card(data: &Map<String, Value>) -> El {
    let mut card = col().key("memory-profile").w_full().gap(6.0);
    let now = crate::clock::now();
    for (key, value) in data {
        let text = if key.to_ascii_lowercase().ends_with("_ms")
            && let Some(ms) = value.as_f64()
            && ms > 1e12
        {
            crate::clock::instant_label(ms as u64, &now)
        } else {
            memory_profile_value(value)
        };
        if text.is_empty() {
            continue;
        }
        card = card.child(
            row()
                .w_full()
                .items_start()
                .gap(10.0)
                .child(label(key.as_str(), 12.0, 600.0, MUTED))
                .child(
                    label(text.as_str(), 12.0, 450.0, TEXT)
                        .wrap_anywhere()
                        .grow(1.0),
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

fn memory_source_switch(state: &State) -> Option<El> {
    let stats = state.memory_stats.as_ref()?;
    if stats.backend.is_none() && stats.available_backends.is_empty() {
        return None;
    }
    let mut group = row()
        .key("memory-backends")
        .role("group")
        .label(crate::i18n::localize("Memory source".into()))
        .gap(4.0)
        .flex_wrap();
    for (name, title) in [
        ("everos", "Local EverOS"),
        ("everos-cloud", "EverOS Cloud"),
        ("everme", "EverMe"),
    ] {
        let available = stats.available_backends.iter().any(|other| other == name);
        let selected = stats.backend.as_deref() == Some(name);
        let enabled = available && !state.memory_switch_busy;
        let (bg, ink) = if selected {
            (GOLD, BASE)
        } else if enabled {
            (PANEL, TEXT)
        } else {
            (RAISED, FAINT)
        };
        let mut control = row()
            .key(format!("memory-backend-{name}"))
            .role("button")
            .label(crate::i18n::localize(title.into()))
            .checked(selected)
            .focusable(enabled)
            .disabled(!enabled)
            .h(30.0)
            .px(10.0)
            .center()
            .radius(CTL_R)
            .fill(color(bg))
            .child(label(title, 12.0, 600.0, ink));
        if enabled {
            control = control.on_press(move |s: &mut State| {
                s.switch_memory_backend(name);
            });
            if !selected {
                control = control.hover_fill(color(WASH));
            }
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
const HERO_HOVER: Tone = Tone::rgba(0xfffdf5, 0.12, 0xfffdf5, 0.12);

const MEMORY_COMPACT_WIDTH: f32 = 920.0;
const MEMORY_PHONE_WIDTH: f32 = PHONE;
const MEMORY_SHORT_HEIGHT: f32 = 620.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct MemoryPageLayout {
    compact: bool,
    phone: bool,
    short: bool,
}

fn memory_page_layout(width: f32, height: f32) -> MemoryPageLayout {
    MemoryPageLayout {
        compact: width < MEMORY_COMPACT_WIDTH,
        phone: width < MEMORY_PHONE_WIDTH,
        short: height < MEMORY_SHORT_HEIGHT,
    }
}

impl MemoryPageLayout {
    fn padding(self) -> f32 {
        if self.compact { 16.0 } else { 28.0 }
    }

    fn gap(self) -> f32 {
        if self.compact { 10.0 } else { 14.0 }
    }

    fn hero_padding(self) -> f32 {
        if !self.compact {
            18.0
        } else if self.short {
            8.0
        } else {
            12.0
        }
    }

    fn hero_gap(self) -> f32 {
        if self.compact { 2.0 } else { 3.0 }
    }

    fn hero_height(self) -> f32 {
        if !self.compact {
            200.0
        } else if self.short {
            120.0
        } else {
            176.0
        }
    }

    fn hero_title_size(self) -> f32 {
        if self.short {
            22.0
        } else if self.compact {
            26.0
        } else {
            30.0
        }
    }

    fn hero_shows_sub(self) -> bool {
        !self.short
    }

    fn figure_size(self, content_width: f32) -> (f32, f32) {
        if !self.compact {
            (
                crate::memory_figure::FIGURE_WIDTH,
                crate::memory_figure::FIGURE_HEIGHT,
            )
        } else if self.phone {
            (
                (content_width - 24.0).max(16.0),
                if self.short { 64.0 } else { 76.0 },
            )
        } else {
            (180.0, self.hero_height())
        }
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
                        .italic()
                        .color(color(GOLD)),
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
        .font(TextStyle::new(size, 500.0).lh(size + 4.0))
        .color(color(HERO_TEXT));
    if wrap { title.wrap() } else { title }
}

fn memory_hero(state: &State, pane: MemoryPane, page: MemoryPageLayout, content_width: f32) -> El {
    let stats = state.memory_stats.as_ref();
    let hero = memory_hero_state(stats, &state.memory_kind, pane);
    let everme = stats.is_some_and(|stats| stats.backend.as_deref() == Some("everme"));
    let mut text_col = if page.phone {
        col().w_full().min_w(0.0)
    } else {
        col().grow(1.0).min_w(0.0).h_full()
    }
    .padding(page.hero_padding())
    .gap(page.hero_gap());
    if everme {
        let connected = !state.memory_switching
            && stats.is_some_and(|stats| stats.everme_status.as_deref() == Some("ready"));
        let said = if connected {
            "Connected to EverMe"
        } else {
            "EverMe"
        };
        text_col = text_col.child(row().key("memory-hero-eyebrow").role("status").child(label(
            said,
            12.0,
            500.0,
            HERO_ACCENT,
        )));
    } else if let Some(source) = hero.source {
        let source = crate::i18n::localize(source.to_owned());
        let said = crate::i18n::fill("[ Kept by {source} ]", &[("source", &source)]);
        text_col = text_col.child(row().key("memory-hero-eyebrow").child(label(
            said.as_str(),
            12.0,
            500.0,
            HERO_ACCENT,
        )));
    }
    text_col = text_col.child(memory_title(page.hero_title_size(), page.compact));
    if page.hero_shows_sub() {
        let sub = if everme {
            "Search your memories, read your profile, or look up episodes and cases by session."
        } else {
            "Every session leaves a trace: episodes, a profile of you, and the cases and skills learned from them."
        };
        text_col = text_col.child(
            label(sub, 13.0, 450.0, HERO_TEXT)
                .max_w(520.0)
                .wrap_anywhere(),
        );
    }
    if !page.phone {
        text_col = text_col.child(rune::spacer());
    }
    let mut kpi_items = Vec::with_capacity(4);
    for kind in ["episode", "profile", "agent_case", "agent_skill"] {
        let word = crate::i18n::localize(memory_kind_label(kind).to_owned());
        let pressed = hero.switchable && state.memory_kind == kind;
        let mut inner = col().w_full().min_w(0.0).gap(1.0);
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
            inner = inner.child(label(value.as_str(), 20.0, 500.0, HERO_TEXT));
        }
        inner = inner.child(label(word.as_str(), 12.5, 450.0, HERO_KPI));
        let mut kpi = col()
            .key(format!("memory-kind-{kind}"))
            .role("button")
            .label(word.clone())
            .checked(pressed)
            .focusable(hero.switchable)
            .disabled(!hero.switchable)
            .grow(1.0)
            .min_w(0.0)
            .px(if page.phone { 10.0 } else { 14.0 })
            .py(4.0)
            .radius(6.0)
            .child(inner);
        if pressed {
            kpi = kpi.border_sides([0.0, 0.0, 2.0, 0.0], color(HERO_ACCENT));
        }
        if hero.switchable {
            kpi = kpi
                .hover_fill(color(HERO_HOVER))
                .on_press(move |s: &mut State| s.set_memory_kind(kind));
        }
        kpi_items.push(kpi);
    }
    let kpis = if page.phone {
        let mut grid = col().key("memory-kpis").w_full().gap(6.0);
        let mut items = kpi_items.into_iter();
        for _ in 0..2 {
            let mut line = row().w_full().gap(6.0);
            if let Some(first) = items.next() {
                line = line.child(first);
            }
            if let Some(second) = items.next() {
                line = line.child(second);
            }
            grid = grid.child(line);
        }
        grid
    } else {
        let mut strip = row().key("memory-kpis").w_full().max_w(540.0);
        for item in kpi_items {
            strip = strip.child(item);
        }
        strip
    };
    text_col = text_col.child(kpis);
    let (figure_width, figure_height) = page.figure_size(content_width);
    if page.phone {
        let mut hero_col = col()
            .key("memory-hero")
            .w_full()
            .radius(16.0)
            .clip_rounded(16.0)
            .fill(color(HERO_FROM))
            .linear_gradient(
                100f32.to_radians(),
                [
                    (0.0, color(HERO_FROM)),
                    (0.42, color(HERO_FROM)),
                    (1.0, color(HERO_TO)),
                ],
            )
            .child(text_col);
        if figure_width >= 16.0 && figure_height >= 16.0 {
            hero_col = hero_col.child(
                row()
                    .w_full()
                    .px(12.0)
                    .pb(if page.short { 8.0 } else { 10.0 })
                    .child(memory_figure(
                        state,
                        hero.shape,
                        figure_width,
                        figure_height,
                    )),
            );
        }
        hero_col
    } else {
        row()
            .key("memory-hero")
            .w_full()
            .h(page.hero_height())
            .radius(16.0)
            .clip_rounded(16.0)
            .fill(color(HERO_FROM))
            .linear_gradient(
                100f32.to_radians(),
                [
                    (0.0, color(HERO_FROM)),
                    (0.42, color(HERO_FROM)),
                    (1.0, color(HERO_TO)),
                ],
            )
            .child(text_col)
            .child(memory_figure(
                state,
                hero.shape,
                figure_width,
                figure_height,
            ))
    }
}

/// A pane the memory page shows in place of the store: a title, the
/// sentence that says why there is nothing to read, and an optional way out.
fn memory_pane_shell(
    key: &str,
    title: &str,
    detail: &str,
    action: Option<(&str, &str, fn(&mut State))>,
    compact: bool,
) -> El {
    let mut inner = col()
        .key(key)
        .w_full()
        .max_w(460.0)
        .padding(if compact { 16.0 } else { 22.0 })
        .gap(if compact { 8.0 } else { 10.0 })
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label(title, FS_TITLE, 500.0, TEXT))
        .child(label(detail, 12.0, 450.0, MUTED).wrap_anywhere());
    if let Some((key, title, action)) = action {
        inner = inner.child(button(key, title, false, true, action));
    }
    col().w_full().grow(1.0).center().child(inner)
}

/// The local backend with no server: the one action that brings it back.
fn memory_local_panel(state: &State, compact: bool) -> El {
    let theirs = state
        .memory_stats
        .as_ref()
        .is_some_and(|stats| !stats.local_startable);
    let mut inner = col()
        .key("memory-local-panel")
        .w_full()
        .max_w(460.0)
        .padding(if compact { 16.0 } else { 22.0 })
        .gap(if compact { 8.0 } else { 10.0 })
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label("Local EverOS is not running", 16.0, 620.0, TEXT))
        .child(
            label(
                if theirs {
                    "This EverOS is one you manage, so Raven does not start it. Start it yourself; Raven reads it as soon as it answers."
                } else {
                    "Start it here; Raven uses it to keep long-term memory on this machine."
                },
                12.0,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    if theirs {
        inner = inner.child(button(
            "memory-local-recheck",
            "Check again",
            false,
            !state.memory_local_busy,
            State::recheck_memory,
        ));
    } else {
        inner = inner.child(button(
            "memory-local-start",
            if state.memory_local_busy {
                "Starting..."
            } else {
                "Start EverOS"
            },
            true,
            !state.memory_local_busy,
            State::start_memory_local,
        ));
    }
    if let Some(error) = &state.memory_local_error {
        inner = inner.child(
            row()
                .key("memory-local-error")
                .role("alert")
                .child(label(error, 12.0, 450.0, ERROR).wrap_anywhere()),
        );
    }
    col().w_full().grow(1.0).center().child(inner)
}

/// The hosted backend with no key on file, or with a key being replaced: one
/// field and one save, the way the web client's panel does it.
fn memory_cloud_panel(state: &State, compact: bool) -> El {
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
    let mut input = text_input(
        &state.memory_cloud_key,
        TextStyle::new(13.0, 450.0).lh(19.0),
    )
    .key("memory-cloud-key")
    .label(crate::i18n::localize("EverOS Cloud API key".into()))
    .grow(1.0)
    .min_w(0.0)
    .h(34.0)
    .px(9.0)
    .color(color(TEXT))
    .placeholder(
        crate::i18n::localize("EverOS Cloud API key".into()),
        color(MUTED),
    )
    .secure()
    .on_edit(|s: &mut State| &mut s.memory_cloud_key)
    .on_submit(|s: &mut State, _| s.save_memory_cloud_key());
    if state.memory_cloud_busy {
        input = input.disabled(true);
    }
    let ready = !state.memory_cloud_busy && !state.memory_cloud_key.text.trim().is_empty();
    let mut inner = col()
        .key("memory-cloud-panel")
        .w_full()
        .max_w(460.0)
        .padding(if compact { 16.0 } else { 22.0 })
        .gap(if compact { 8.0 } else { 10.0 })
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label(title, FS_TITLE, 500.0, TEXT))
        .child(label(sub, 12.0, 450.0, MUTED).wrap_anywhere())
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(input)
                .child(button(
                    "memory-cloud-save",
                    if state.memory_cloud_busy {
                        "Checking..."
                    } else {
                        "Save"
                    },
                    true,
                    ready,
                    State::save_memory_cloud_key,
                )),
        );
    if let Some(error) = &state.memory_cloud_error {
        inner = inner.child(
            row()
                .key("memory-cloud-error")
                .role("alert")
                .child(label(error, 12.0, 450.0, ERROR).wrap_anywhere()),
        );
    }
    inner = inner.child(
        row()
            .key("memory-cloud-get")
            .role("button")
            .label(crate::i18n::localize(
                "Get a key at everos.evermind.ai".into(),
            ))
            .focusable(true)
            .px(5.0)
            .py(1.0)
            .radius(4.0)
            .hover_fill(color(WASH))
            .child(label("Get a key at everos.evermind.ai", 12.0, 500.0, GOLD))
            .on_press(|s: &mut State, tx: &mut rune::Tx| {
                s.open_link("https://everos.evermind.ai", tx)
            }),
    );
    col().w_full().grow(1.0).center().child(inner)
}

/// EverMe selected but not connected yet: what stands in for the store and
/// the one check that reads it again.
fn memory_everme_panel(state: &State, compact: bool) -> El {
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
    memory_pane_shell(
        "memory-everme-panel",
        title,
        detail,
        Some((
            "memory-everme-recheck",
            "Check again",
            State::recheck_memory,
        )),
        compact,
    )
}

/// The store was consulted but this page has nothing to read: the gateway's
/// note says where the memories live instead.
fn memory_note_panel(state: &State, compact: bool) -> El {
    let note = state
        .memory_stats
        .as_ref()
        .and_then(|stats| stats.note.as_deref())
        .unwrap_or("");
    memory_pane_shell(
        "memory-note-panel",
        "Long-term memory is not connected",
        note,
        None,
        compact,
    )
}

/// The memory store could not be read: the service's own sentence, and the
/// one retry that reads it again.
fn memory_error_panel(detail: &str, compact: bool) -> El {
    let inner = col()
        .key("memory-error-panel")
        .w_full()
        .max_w(460.0)
        .padding(if compact { 16.0 } else { 22.0 })
        .gap(if compact { 8.0 } else { 10.0 })
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label("Can't reach the memory service", 16.0, 620.0, TEXT))
        .child(label(detail, 12.0, 450.0, ERROR).wrap_anywhere())
        .child(label("Retry once it is back up.", 12.0, 450.0, MUTED).wrap_anywhere())
        .child(button(
            "memory-error-retry",
            "Retry",
            false,
            true,
            State::recheck_memory,
        ));
    col().w_full().grow(1.0).center().child(inner)
}

fn memory_switching_panel() -> El {
    col()
        .key("memory-switching")
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .center()
        .gap(6.0)
        .child(
            row()
                .role("status")
                .child(label("Switching...", 15.0, 600.0, TEXT)),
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
        crate::i18n::fill("Page {p}", &[("p", &state.memory_page.to_string())])
    } else {
        crate::i18n::fill(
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
    Some(
        row()
            .key("memory-pager")
            .w_full()
            .center_y()
            .justify_between()
            .child(caption_button(
                "memory-prev",
                "Previous page",
                !state.memory_busy && state.memory_page > 1,
                |s: &mut State| s.memory_page_by(-1),
            ))
            .child(label(position.as_str(), 11.0, 450.0, MUTED))
            .child(caption_button(
                "memory-next",
                "Next page",
                next_enabled,
                |s: &mut State| s.memory_page_by(1),
            )),
    )
}

fn memory_side(state: &State, width: Option<f32>) -> El {
    let narrow = width.is_none();
    let items = state.memory_items.as_deref().unwrap_or(&[]);
    let query = state.memory_query.text.trim();
    let loading = state.memory_busy || state.memory_items.is_none();
    let mut side = col().key("memory-side").min_h(0.0).gap(6.0);
    side = if let Some(width) = width {
        side.w(width).h_full()
    } else {
        side.w_full().grow(1.0)
    };
    side = side.child(label(
        memory_kind_hint(&state.memory_kind),
        11.5,
        450.0,
        MUTED,
    ));
    let can_read_session = state
        .memory_stats
        .as_ref()
        .is_some_and(|stats| stats.backend.as_deref() == Some("everme"))
        && (state.memory_kind == "episode" || state.memory_kind == "agent_case");
    if can_read_session {
        side = side.child(
            row()
                .key("memory-lookup")
                .role("group")
                .label(crate::i18n::localize("Find memories by".into()))
                .gap(4.0)
                .child(button(
                    "memory-lookup-search",
                    "Search",
                    !state.memory_by_session,
                    true,
                    |s| s.set_memory_by_session(false),
                ))
                .child(button(
                    "memory-lookup-session",
                    "By session",
                    state.memory_by_session,
                    true,
                    |s| s.set_memory_by_session(true),
                )),
        );
    }
    let search_name = if state.memory_by_session {
        "Raven session ID"
    } else {
        "Search memories"
    };
    let mut search = text_input(&state.memory_query, TextStyle::new(12.5, 450.0))
        .key("memory-search")
        .label(crate::i18n::localize(search_name.into()))
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize(search_name.into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.memory_query)
        .on_submit(|s: &mut State, _| s.search_memory());
    if state.memory_busy {
        search = search.disabled(true);
    }
    side = side.child(search);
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
        let mut list = col()
            .key("memory-list")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .scroll(ScrollSpec::default())
            .gap(3.0);
        if items.is_empty() {
            if loading {
                let mut wait = col().key("memory-list-wait").w_full().gap(6.0);
                for _ in 0..3 {
                    wait = wait.child(el().w_full().h(34.0).radius(6.0).fill(color(PANEL)));
                }
                list = list.child(wait);
            } else if let Some(note) = state.memory_note.as_deref().filter(|note| !note.is_empty())
            {
                list = list.child(label(note, 12.0, 450.0, MUTED).wrap_anywhere());
            } else if !query.is_empty() {
                let said = crate::i18n::fill("No memories match \"{q}\"", &[("q", query)]);
                list = list.child(label(said.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
            }
        }
        for item in items {
            list = list.child(memory_row(state, item));
        }
        side = side.child(page_scroll(list, "memory-list"));
        if let Some(pager) = memory_pager(state) {
            side = side.child(pager);
        }
        if !state.memory_by_session && !items.is_empty() {
            let total = state.memory_total.to_string();
            let said = if !query.is_empty() {
                crate::i18n::fill("{n} matches", &[("n", &total)])
            } else {
                crate::i18n::fill("{n} total", &[("n", &total)])
            };
            side = side.child(
                row()
                    .key("memory-count")
                    .role("status")
                    .w_full()
                    .child(label(said.as_str(), 11.0, 450.0, MUTED)),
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
        col().key("memory-empty").w_full().grow(1.0).center().child(
            label(
                if state.memory_by_session {
                    "Enter the Raven session ID used to save the conversation."
                } else {
                    "Enter a topic to search EverMe."
                },
                13.0,
                500.0,
                MUTED,
            )
            .wrap_anywhere(),
        )
    } else {
        col()
            .key("memory-empty")
            .w_full()
            .grow(1.0)
            .center()
            .gap(6.0)
            .child(label("No memories yet", 15.0, 620.0, TEXT))
            .child(
                label("They build up as you work with Raven.", 12.0, 450.0, MUTED).wrap_anywhere(),
            )
    }
}

fn memory_profile_pane(item: &MemoryItem) -> El {
    let data = item.profile_data.clone().unwrap_or_default();
    page_scroll(
        col()
            .key("memory-profile-pane")
            .w_full()
            .grow(1.0)
            .min_w(0.0)
            .scroll(ScrollSpec::default())
            .child(memory_profile_card(&data)),
        "memory-profile-pane",
    )
}

fn memory_main(state: &State, items: &[MemoryItem], query: &str) -> El {
    let loading = state.memory_busy || state.memory_items.is_none();
    if state.memory_kind == "profile" {
        return match items.first() {
            Some(item) => memory_profile_pane(item),
            None if loading => col().w_full().grow(1.0),
            None => memory_empty_none(state),
        };
    }
    if let Some(item) = state
        .memory_selected
        .as_deref()
        .and_then(|id| items.iter().find(|item| item.id == id))
    {
        return memory_detail(item);
    }
    if items.is_empty() && query.is_empty() && !loading {
        return memory_empty_none(state);
    }
    if items.is_empty() && loading {
        return col().w_full().grow(1.0);
    }
    col()
        .w_full()
        .grow(1.0)
        .center()
        .child(label("Pick a memory on the left", 13.0, 500.0, MUTED))
}

fn memory_phone_body(state: &State, items: &[MemoryItem], query: &str) -> El {
    if state.memory_kind == "profile" {
        return memory_main(state, items, query);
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
            .child(memory_detail(item));
    }
    memory_side(state, None)
}

fn memory_page(state: &State, layout: Layout) -> El {
    let usable_width = (layout.width - layout.safe_left - layout.safe_right).max(0.0);
    let page = memory_page_layout(usable_width, layout.visible_height());
    let padding = page.padding();
    let content_width = (usable_width - 2.0 * padding).max(0.0);
    let pane = memory_pane(
        state.memory_stats.as_ref(),
        state.memory_cloud_rejected,
        state.memory_cloud_editing,
        state.memory_switching,
        state.memory_error.is_some(),
    );
    let mut panel = col()
        .key("memory-page")
        .w_full()
        .h_full()
        .padding(padding)
        .gap(page.gap())
        .fill(color(PAGE));
    let close = icon_button(
        "memory-close",
        &icons::CLOSE,
        "Close",
        false,
        true,
        State::close_memory,
    );
    if page.phone {
        let mut header = col().w_full().gap(6.0).child(
            row()
                .w_full()
                .min_h(33.0)
                .center_y()
                .justify_between()
                .child(label(
                    shared_word("gui.page.memory", "Memory").as_str(),
                    FS_PAGE,
                    600.0,
                    TEXT,
                ))
                .child(close),
        );
        if let Some(switch) = memory_source_switch(state) {
            header = header.child(switch);
        }
        panel = panel.child(header);
    } else {
        let mut header = row().w_full().center_y().justify_between().child(label(
            shared_word("gui.page.memory", "Memory").as_str(),
            FS_PAGE,
            600.0,
            TEXT,
        ));
        let mut end = row().center_y().gap(10.0);
        if let Some(switch) = memory_source_switch(state) {
            end = end.child(switch);
        }
        end = end.child(close);
        header = header.child(end);
        panel = panel.child(header);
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
                    450.0,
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
    if let Some(notice) = &state.memory_switch_notice {
        panel = panel.child(
            row()
                .key("memory-switch-notice")
                .role("status")
                .child(label(notice, 12.0, 450.0, MUTED).wrap_anywhere()),
        );
    }
    if let Some(error) = &state.memory_switch_error {
        panel = panel.child(
            row()
                .key("memory-switch-error")
                .role("alert")
                .child(label(error, 12.0, 450.0, ERROR).wrap_anywhere()),
        );
    }
    let cloud_change = pane == MemoryPane::Store
        && state.memory_stats.as_ref().is_some_and(|stats| {
            stats.backend.as_deref() == Some("everos-cloud")
                && stats.cloud_key_set
                && !state.memory_cloud_rejected
        });
    if cloud_change {
        panel = panel.child(caption_button(
            "memory-cloud-change",
            "Change key",
            !state.memory_cloud_busy,
            State::edit_memory_cloud_key,
        ));
    }
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    panel = panel.child(memory_hero(state, pane, page, content_width));
    match pane {
        MemoryPane::LocalStart => return panel.child(memory_local_panel(state, page.compact)),
        MemoryPane::CloudKey => return panel.child(memory_cloud_panel(state, page.compact)),
        MemoryPane::EverMeSetup => return panel.child(memory_everme_panel(state, page.compact)),
        MemoryPane::Note => return panel.child(memory_note_panel(state, page.compact)),
        MemoryPane::Error => {
            return panel.child(memory_error_panel(
                state.memory_error.as_deref().unwrap_or(""),
                page.compact,
            ));
        }
        MemoryPane::Switching | MemoryPane::Store => {}
    }
    let items = state.memory_items.as_deref().unwrap_or(&[]);
    let query = state.memory_query.text.trim();
    if page.phone {
        if pane == MemoryPane::Switching {
            return panel.child(memory_switching_panel());
        }
        return panel.child(memory_phone_body(state, items, query));
    }
    let main = if pane == MemoryPane::Switching {
        memory_switching_panel()
    } else {
        memory_main(state, items, query)
    };
    let mut body = row()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(if page.compact { 12.0 } else { 18.0 });
    if state.memory_kind != "profile" {
        let side_width = if page.compact {
            (content_width * 0.34).clamp(200.0, 280.0)
        } else {
            360.0
        };
        body = body
            .child(memory_side(state, Some(side_width)))
            .child(el().w(1.0).h_full().fill(color(RULE)));
    }
    panel.child(body.child(main))
}

fn subagent_row(state: &State, call: &SubagentCall) -> El {
    let selected = state.subagent_selected.as_deref() == Some(call.id.as_str());
    let id = call.id.clone();
    let ink = match call.status.as_str() {
        "run" => GOLD,
        "ok" => GREEN,
        "error" | "cancelled" => ERROR,
        _ => MUTED,
    };
    let title = if call.label.is_empty() {
        call.id.as_str()
    } else {
        call.label.as_str()
    };
    let mut item = row()
        .key(format!("subagent-{}", call.id))
        .role("button")
        .label(title)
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
        .child(el().size(6.0, 6.0).radius(3.0).fill(color(ink)))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(label(title, 12.5, 550.0, if selected { TEXT } else { MUTED }).truncate())
                .child(label(
                    crate::i18n::fill(
                        "{status} / {count} messages",
                        &[
                            ("status", &call.status),
                            ("count", &call.message_count.to_string()),
                        ],
                    ),
                    10.5,
                    450.0,
                    MUTED,
                )),
        )
        .child(label(
            call.agent.as_deref().unwrap_or("raven"),
            10.5,
            450.0,
            MUTED,
        ));
    item = item.on_press(move |s: &mut State| s.select_subagent(&id));
    item
}

fn subagent_message_row(message: &SubagentMessage) -> El {
    let role = if message.role.is_empty() {
        "message"
    } else {
        message.role.as_str()
    };
    col()
        .w_full()
        .gap(2.0)
        .padding(8.0)
        .radius(6.0)
        .fill(color(PANEL))
        .child(label(role, 10.5, 600.0, MUTED))
        .child(label(message.text.as_str(), 12.0, 450.0, TEXT).wrap_anywhere())
}

fn subagents_page(state: &State) -> El {
    let mut panel = col()
        .key("subagents-page")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .padding(14.0)
        .gap(10.0)
        .fill(color(BASE));
    panel = panel.child(subagents_tab_row(state));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    panel = panel.child(match state.subagents_tab {
        SubagentsTab::Calls => subagent_calls_body(state),
        SubagentsTab::Instances => subagent_instances_body(state),
    });
    panel
}

/// The delegated calls the main agent made, and the record of the one open.
fn subagent_calls_body(state: &State) -> El {
    if state.selected.is_none() {
        return col().grow(1.0).center().child(label(
            "Open a session to see its subagent calls.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    let Some(calls) = &state.subagent_calls else {
        return col().grow(1.0).center().child(label(
            if state.subagent_busy {
                "Loading subagent calls..."
            } else {
                "No subagent calls loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    let mut panel = col().w_full().grow(1.0).min_h(0.0).gap(10.0);
    panel = panel.child(label(
        crate::i18n::fill(
            "{count} subagent calls",
            &[("count", &calls.len().to_string())],
        ),
        12.0,
        500.0,
        MUTED,
    ));
    let mut list = col()
        .key("subagent-calls")
        .w_full()
        .max_h(220.0)
        .scroll(ScrollSpec::default())
        .gap(3.0);
    if calls.is_empty() {
        list = list.child(label("No background subagent calls.", 12.0, 450.0, MUTED));
    }
    for call in calls {
        list = list.child(subagent_row(state, call));
    }
    let detail = match &state.subagent_context {
        Some(context) => {
            let title = if context.label.is_empty() {
                context.id.as_str()
            } else {
                context.label.as_str()
            };
            let mut detail = col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .gap(8.0)
                .child(label(title, 15.0, 620.0, TEXT).wrap_anywhere())
                .child(label(
                    format!(
                        "{} / {} / {} messages",
                        context.status,
                        if context.agent.is_empty() {
                            "raven"
                        } else {
                            context.agent.as_str()
                        },
                        context.messages.len()
                    ),
                    11.5,
                    450.0,
                    MUTED,
                ));
            if let Some(tokens) = context.tokens {
                detail = detail.child(label(
                    format!(
                        "{} tokens ({} in / {} out)",
                        tokens,
                        context.tokens_in.unwrap_or(0),
                        context.tokens_out.unwrap_or(0)
                    ),
                    11.0,
                    450.0,
                    MUTED,
                ));
            }
            if !context.tool_calls.is_empty() {
                detail = detail.child(
                    label(
                        crate::i18n::fill(
                            "Tools: {tools}",
                            &[("tools", &context.tool_calls.join(", "))],
                        ),
                        11.0,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                );
            }
            let mut actions = row().w_full().gap(8.0).child(button(
                "subagent-open-desk",
                "Open in Desk",
                false,
                true,
                State::open_subagent_in_desk,
            ));
            if context.status == "run" {
                actions = actions.child(button(
                    "subagent-interrupt",
                    "Interrupt",
                    false,
                    !state.subagent_busy,
                    State::interrupt_subagent,
                ));
            }
            detail = detail.child(actions);
            let mut messages = col()
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .gap(5.0);
            for message in &context.messages {
                messages = messages.child(subagent_message_row(message));
            }
            detail = detail.child(messages);
            if let Some(status) = &state.subagent_status {
                detail = detail.child(label(status.as_str(), 12.0, 450.0, MUTED));
            }
            detail
        }
        None => col().grow(1.0).center().child(label(
            if state.subagent_context_busy {
                "Loading subagent..."
            } else {
                "Select a subagent call"
            },
            13.0,
            500.0,
            MUTED,
        )),
    };
    panel.child(
        col()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(10.0)
            .child(list)
            .child(el().w_full().h(1.0).fill(color(RULE)))
            .child(detail),
    )
}

/// The two things the page shows, and which one is open.
fn subagents_tab_row(state: &State) -> El {
    row()
        .key("subagents-tabs")
        .w_full()
        .gap(8.0)
        .child(subagents_tab_chip(
            "subagents-tab-calls",
            "Calls",
            state.subagents_tab == SubagentsTab::Calls,
            |s: &mut State| s.set_subagents_tab(SubagentsTab::Calls),
        ))
        .child(subagents_tab_chip(
            "subagents-tab-instances",
            "Instances",
            state.subagents_tab == SubagentsTab::Instances,
            |s: &mut State| s.set_subagents_tab(SubagentsTab::Instances),
        ))
}

fn subagents_tab_chip(
    key: &str,
    title: &str,
    selected: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .h(28.0)
        .px(12.0)
        .center()
        .radius(14.0)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .child(label(
            title.as_str(),
            11.5,
            600.0,
            if selected { TEXT } else { MUTED },
        ))
        .on_press(action)
}

/// The instances this session has used, and the conversation of the one open.
fn subagent_instances_body(state: &State) -> El {
    if state.selected.is_none() {
        return col().grow(1.0).center().child(label(
            "Open a session to see its subagent instances.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    let Some(instances) = &state.subagent_instances else {
        return col().grow(1.0).center().child(label(
            if state.subagent_instances_busy {
                "Loading subagent instances..."
            } else {
                "No subagent instances loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    let mut list = col()
        .key("subagent-instances")
        .w_full()
        .max_h(220.0)
        .scroll(ScrollSpec::default())
        .gap(3.0);
    list = list.child(instance_new_row(state));
    if instances.is_empty() {
        list = list.child(label(
            "No subagent instances in this session.",
            12.0,
            450.0,
            MUTED,
        ));
    }
    for instance in instances {
        list = list.child(instance_row(state, instance));
    }
    let mut panel = col().w_full().grow(1.0).min_h(0.0).gap(10.0);
    panel = panel.child(label(
        crate::i18n::fill(
            "{count} subagent instances",
            &[("count", &instances.len().to_string())],
        ),
        12.0,
        500.0,
        MUTED,
    ));
    if state.subagent_pending_handoff > 0 {
        panel = panel.child(label(
            crate::i18n::fill(
                "{count} messages still to report to Raven",
                &[("count", &state.subagent_pending_handoff.to_string())],
            ),
            11.5,
            500.0,
            GOLD,
        ));
    }
    panel.child(
        col()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(10.0)
            .child(list)
            .child(el().w_full().h(1.0).fill(color(RULE)))
            .child(instance_detail_view(state)),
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
        list = list.child(
            row()
                .w_full()
                .gap(8.0)
                .child(label(name.as_str(), 12.0, 450.0, TEXT).grow(1.0).truncate())
                .child(caption_button(
                    &format!("instance-new-{name}"),
                    "Start",
                    !starting,
                    {
                        let name = name.clone();
                        move |s: &mut State| s.create_subagent_instance(&name)
                    },
                )),
        );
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

/// The ink a status wears, the same ladder the delegated calls use.
fn instance_status_ink(status: &str) -> Tone {
    match status {
        "run" | "running" | "pending" => GOLD,
        "ok" | "done" | "completed" => GREEN,
        "error" | "failed" | "cancelled" | "interrupted" => ERROR,
        _ => MUTED,
    }
}

/// One instance the session has used.
fn instance_row(state: &State, instance: &InstanceRow) -> El {
    let selected = state
        .subagent_instance_selected
        .as_ref()
        .is_some_and(|(agent, handle)| agent == &instance.agent && handle == &instance.handle);
    let agent = instance.agent.clone();
    let handle = instance.handle.clone();
    let title = instance
        .title
        .clone()
        .filter(|title| !title.trim().is_empty())
        .unwrap_or_else(|| instance.handle.clone());
    let mut item = row()
        .key(format!("instance-{}-{}", instance.agent, instance.handle))
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .h(46.0)
        .center_y()
        .gap(8.0)
        .px(9.0)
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
                .fill(color(instance_status_ink(instance.status.as_str()))),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(
                    label(
                        title.as_str(),
                        12.5,
                        550.0,
                        if selected { TEXT } else { MUTED },
                    )
                    .truncate(),
                )
                .child(label(instance.agent.as_str(), 10.5, 450.0, MUTED)),
        )
        .child(label(instance.status.as_str(), 10.5, 600.0, MUTED));
    if instance.resumable {
        item = item.child(label("resumable", 10.0, 500.0, GREEN));
    }
    if let Some(clock) = instance_turn_clock(instance) {
        item = item.child(mono_label(clock.as_str(), 10.5, 500.0, GOLD).key(format!(
            "instance-clock-{}-{}",
            instance.agent, instance.handle
        )));
    }
    if instance.run_title.is_some() {
        item = item.child(label("from graph", 10.0, 500.0, GOLD));
    }
    item.on_press(move |s: &mut State| s.open_subagent_instance(&agent, &handle))
}

/// One instance's own conversation, and the one action its state calls for.
fn instance_detail_view(state: &State) -> El {
    let Some((agent, handle)) = state.subagent_instance_selected.clone() else {
        return col()
            .grow(1.0)
            .center()
            .child(label("Select an instance", 13.0, 500.0, MUTED));
    };
    let instance = state.selected_subagent_instance().cloned();
    let title = instance
        .as_ref()
        .and_then(|row| row.title.clone())
        .filter(|title| !title.trim().is_empty())
        .unwrap_or_else(|| handle.clone());
    let status = instance
        .as_ref()
        .map(|row| row.status.clone())
        .unwrap_or_default();
    let mut panel = col()
        .key("instance-detail")
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .gap(8.0)
        .child(label(title.as_str(), 15.0, 620.0, TEXT).wrap_anywhere())
        .child(
            row()
                .w_full()
                .gap(10.0)
                .child(label(agent.as_str(), 11.0, 500.0, MUTED))
                .child(label(handle.as_str(), 11.0, 500.0, MUTED))
                .child(label(
                    status.as_str(),
                    11.0,
                    600.0,
                    instance_status_ink(status.as_str()),
                )),
        );
    if let Some(clock) = instance.as_ref().and_then(instance_turn_clock) {
        panel = panel.child(mono_label(clock.as_str(), 11.0, 600.0, GOLD));
    }
    if let Some(run_title) = instance.as_ref().and_then(|row| row.run_title.clone()) {
        panel = panel.child(label(run_title.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
    }
    panel = panel.child(instance_mode_row(state, &agent, &handle));
    panel = panel.child(instance_model_row(state, &agent, &handle));
    panel = panel.child(
        row()
            .key("instance-desk-row")
            .w_full()
            .gap(8.0)
            .child(button("instance-open-desk", "Open in desk", false, true, {
                let agent = agent.clone();
                let handle = handle.clone();
                move |s: &mut State| s.open_instance_in_desk(&agent, &handle)
            })),
    );
    if state.subagent_instance_forget.as_ref() == Some(&(agent.clone(), handle.clone())) {
        panel = panel.child(
            row()
                .key("instance-forget-row")
                .w_full()
                .gap(8.0)
                .child(
                    label(
                        "Forget this instance? Its records stay on disk.",
                        11.5,
                        600.0,
                        ERROR,
                    )
                    .grow(1.0)
                    .wrap_anywhere(),
                )
                .child(caption_button(
                    "instance-forget-cancel",
                    "Cancel",
                    true,
                    State::cancel_forget_subagent_instance,
                ))
                .child(caption_button(
                    "instance-forget-confirm",
                    "Forget",
                    true,
                    State::confirm_forget_subagent_instance,
                )),
        );
    } else {
        panel = panel.child(row().key("instance-forget").w_full().child(caption_button(
            "instance-forget-ask",
            "Forget",
            true,
            {
                let agent = agent.clone();
                let handle = handle.clone();
                move |s: &mut State| s.ask_forget_subagent_instance(&agent, &handle)
            },
        )));
    }
    let mut turns = col()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(5.0);
    match &state.subagent_instance_turns {
        Some(loaded) if !loaded.is_empty() => {
            for (index, turn) in loaded.iter().enumerate() {
                turns = turns.child(instance_turn_row(turn, index));
            }
        }
        Some(_) => {
            turns = turns.child(label("No turns yet.", 12.0, 450.0, MUTED));
        }
        None => {
            turns = turns.child(label(
                if state.subagent_instance_turns_busy {
                    "Loading the conversation..."
                } else {
                    "No conversation loaded."
                },
                12.0,
                450.0,
                MUTED,
            ));
        }
    }
    panel = panel.child(turns);
    if instance.as_ref().is_some_and(|row| row.resumable) {
        panel = panel.child(instance_composer(state, &agent, &handle, &title));
    }
    if let Some(status) = &state.subagent_instance_status {
        panel = panel.child(label(status.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
    }
    panel
}

/// The rung one instance runs at, and the rungs it may take.
fn instance_mode_row(state: &State, agent: &str, handle: &str) -> El {
    let reply = state.subagent_instance_mode.as_ref();
    let current = reply.and_then(|reply| reply.mode.clone());
    let inherited = reply.and_then(|reply| reply.inherited.clone());
    let modes = reply
        .map(|reply| reply.available_modes.clone())
        .unwrap_or_default();
    let shown = current
        .clone()
        .unwrap_or_else(|| "the agent's own default".to_owned());
    let mut line = row().w_full().gap(8.0).child(
        label(shown.as_str(), 12.0, 450.0, TEXT)
            .grow(1.0)
            .truncate(),
    );
    if current.is_some() {
        line = line.child(caption_button(
            "instance-mode-clear",
            "Use the session's",
            true,
            {
                let agent = agent.to_owned();
                let handle = handle.to_owned();
                move |s: &mut State| s.set_subagent_instance_mode(&agent, &handle, None)
            },
        ));
    }
    if !modes.is_empty() {
        line = line.child(caption_button(
            "instance-mode-toggle",
            if state.subagent_instance_mode_open {
                "Done"
            } else {
                "Change"
            },
            true,
            State::toggle_subagent_instance_mode_list,
        ));
    }
    let mut field = col()
        .key("instance-field-mode")
        .gap(4.0)
        .child(label("Mode", 11.0, 500.0, MUTED))
        .child(line);
    if let Some(inherited) = inherited {
        field = field.child(label(
            crate::i18n::fill(
                "Without an override it runs at {mode}.",
                &[("mode", inherited.as_str())],
            ),
            10.5,
            450.0,
            MUTED,
        ));
    }
    if state.subagent_instance_mode_open {
        let mut list = col()
            .key("instance-mode-list")
            .w_full()
            .max_h(200.0)
            .scroll(ScrollSpec::default())
            .gap(4.0);
        for mode in &modes {
            let id = mode.id.clone();
            let title = mode.name.clone().unwrap_or_else(|| mode.id.clone());
            let selected = current.as_deref() == Some(mode.id.as_str());
            list = list.child(
                row()
                    .w_full()
                    .gap(8.0)
                    .child(
                        label(title.as_str(), 12.0, 450.0, TEXT)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(caption_button(
                        &format!("instance-mode-{id}"),
                        "Use",
                        !selected,
                        {
                            let agent = agent.to_owned();
                            let handle = handle.to_owned();
                            move |s: &mut State| {
                                s.set_subagent_instance_mode(&agent, &handle, Some(id.clone()))
                            }
                        },
                    )),
            );
        }
        field = field.child(list);
    }
    field
}

/// The model one instance runs on, and the models it may take.
fn instance_model_row(state: &State, agent: &str, handle: &str) -> El {
    let reply = state.subagent_instance_model.as_ref();
    let current = reply.and_then(|reply| reply.model.clone());
    let models = reply
        .map(|reply| reply.available_models.clone())
        .unwrap_or_default();
    let shown = current
        .as_ref()
        .and_then(|current| models.iter().find(|choice| &choice.value == current))
        .map(|choice| choice.name.clone())
        .unwrap_or_else(|| current.clone().unwrap_or_default());
    let mut line = row().w_full().gap(8.0).child(
        label(
            if shown.is_empty() {
                "the agent's own"
            } else {
                shown.as_str()
            },
            12.0,
            450.0,
            TEXT,
        )
        .grow(1.0)
        .truncate(),
    );
    if current.is_some() {
        line = line.child(caption_button(
            "instance-model-clear",
            "Use the agent's own",
            true,
            {
                let agent = agent.to_owned();
                let handle = handle.to_owned();
                move |s: &mut State| s.set_subagent_instance_model(&agent, &handle, None)
            },
        ));
    }
    if !models.is_empty() {
        line = line.child(caption_button(
            "instance-model-toggle",
            if state.subagent_instance_model_open {
                "Done"
            } else {
                "Change"
            },
            true,
            State::toggle_subagent_instance_model_list,
        ));
    }
    let mut field = col()
        .key("instance-field-model")
        .gap(4.0)
        .child(label("Model", 11.0, 500.0, MUTED))
        .child(line);
    if state.subagent_instance_model_open {
        let mut list = col()
            .key("instance-model-list")
            .w_full()
            .max_h(200.0)
            .scroll(ScrollSpec::default())
            .gap(4.0);
        for choice in &models {
            let value = choice.value.clone();
            let title = choice.name.clone();
            let selected = current.as_deref() == Some(choice.value.as_str());
            list = list.child(
                row()
                    .w_full()
                    .gap(8.0)
                    .child(
                        label(title.as_str(), 12.0, 450.0, TEXT)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(caption_button(
                        &format!("instance-model-{value}"),
                        "Use",
                        !selected,
                        {
                            let agent = agent.to_owned();
                            let handle = handle.to_owned();
                            move |s: &mut State| {
                                s.set_subagent_instance_model(&agent, &handle, Some(value.clone()))
                            }
                        },
                    )),
            );
        }
        field = field.child(list);
    }
    field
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

/// The box a reader talks to an instance through. Only a stateful instance
/// has one: against a stateless agent every turn starts from nothing.
fn instance_composer(state: &State, agent: &str, handle: &str, name: &str) -> El {
    let running =
        state
            .subagent_instance_running
            .as_ref()
            .is_some_and(|(running_agent, running_handle)| {
                running_agent == agent && running_handle == handle
            });
    let title = crate::i18n::localize(format!("Message to {name}"));
    let placeholder = crate::i18n::localize(format!("Message {name}"));
    let editor = text_input(
        &state.subagent_instance_input,
        TextStyle::new(13.0, 450.0).lh(19.0),
    )
    .key("instance-input")
    .label(title)
    .w_full()
    .min_h(44.0)
    .px(9.0)
    .py(6.0)
    .color(color(TEXT))
    .placeholder(placeholder, color(MUTED))
    .reveal_caret_on_focus(true)
    .on_edit(|s: &mut State| &mut s.subagent_instance_input)
    .on_submit({
        let agent = agent.to_owned();
        let handle = handle.to_owned();
        move |s: &mut State, _| s.send_to_subagent_instance(&agent, &handle)
    });
    let mut actions = row().w_full().gap(8.0).center_y();
    let tray_open = state
        .instance_attach
        .get(&(agent.to_owned(), handle.to_owned()))
        .is_some_and(|entry| entry.open);
    actions = actions.child(button("instance-attach", "Path", tray_open, true, {
        let agent = agent.to_owned();
        let handle = handle.to_owned();
        move |s: &mut State| s.toggle_instance_attach(&agent, &handle)
    }));
    if running {
        actions = actions
            .child(label("The instance is answering.", 11.5, 500.0, GOLD))
            .child(button("instance-stop", "Stop", false, true, {
                let agent = agent.to_owned();
                let handle = handle.to_owned();
                move |s: &mut State| s.stop_subagent_instance_turn(&agent, &handle)
            }));
    } else {
        actions = actions.child(label(
            "Enter sends this message to the instance.",
            11.0,
            450.0,
            MUTED,
        ));
    }
    actions = actions.child(button(
        "instance-send",
        "Send",
        true,
        !state.subagent_instance_send_busy && !state.subagent_instance_input.text.trim().is_empty(),
        {
            let agent = agent.to_owned();
            let handle = handle.to_owned();
            move |s: &mut State| s.send_to_subagent_instance(&agent, &handle)
        },
    ));
    let mut composer = col()
        .key("instance-composer")
        .w_full()
        .gap(6.0)
        .child(editor);
    if let Some(tray) = instance_attach_view(state, agent, handle, "instance") {
        composer = composer.child(tray);
    }
    composer.child(actions)
}

/// One turn of one instance's conversation.
fn instance_turn_row(turn: &DirectTurn, index: usize) -> El {
    let role = if turn.role.is_empty() {
        "message"
    } else {
        turn.role.as_str()
    };
    let mut panel = col()
        .key(format!("instance-turn-{index}"))
        .w_full()
        .gap(2.0)
        .padding(8.0)
        .radius(6.0)
        .fill(color(PANEL))
        .child(label(role, 10.5, 600.0, MUTED));
    if let Some(thought) = &turn.reasoning_content {
        if !thought.trim().is_empty() {
            panel = panel.child(label(thought.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
        }
    }
    if !turn.content.is_empty() {
        panel = panel.child(label(turn.content.as_str(), 12.0, 450.0, TEXT).wrap_anywhere());
    }
    for call in &turn.tool_calls {
        panel = panel.child(label(
            crate::i18n::fill("Called {name}", &[("name", call.name.as_str())]),
            10.5,
            500.0,
            GOLD,
        ));
    }
    if turn.interrupted {
        panel = panel.child(label("This turn was interrupted.", 10.5, 500.0, ERROR));
    }
    if turn.live {
        panel = panel.child(label("running", 10.5, 500.0, GOLD));
    }
    panel
}

/// One of the questions the list answers, with how many rows it holds.
fn agent_filter_chip(
    key: &str,
    title: &str,
    count: usize,
    selected: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    row()
        .key(key)
        .role("button")
        .label(format!("{title} {count}"))
        .focusable(true)
        .h(28.0)
        .px(9.0)
        .center()
        .gap(6.0)
        .radius(14.0)
        .fill(color(if selected { SELECTED } else { PANEL }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .child(label(
            title.as_str(),
            11.5,
            600.0,
            if selected { TEXT } else { MUTED },
        ))
        .child(mono_label(count.to_string(), 11.0, 600.0, MUTED))
        .on_press(action)
}

/// The questions the list answers, with how many rows each holds.
fn agent_filter_row(state: &State) -> El {
    let (all, on, avail, missing) = state.agent_filter_counts();
    row()
        .key("agent-filters")
        .w_full()
        .gap(8.0)
        .child(agent_filter_chip(
            "agent-filter-all",
            "All",
            all,
            state.agent_filter == AgentFilter::All,
            |s: &mut State| s.set_agent_filter(AgentFilter::All),
        ))
        .child(agent_filter_chip(
            "agent-filter-on",
            "Connected",
            on,
            state.agent_filter == AgentFilter::On,
            |s: &mut State| s.set_agent_filter(AgentFilter::On),
        ))
        .child(agent_filter_chip(
            "agent-filter-avail",
            "Available",
            avail,
            state.agent_filter == AgentFilter::Avail,
            |s: &mut State| s.set_agent_filter(AgentFilter::Avail),
        ))
        .child(agent_filter_chip(
            "agent-filter-missing",
            "Not installed",
            missing,
            state.agent_filter == AgentFilter::Missing,
            |s: &mut State| s.set_agent_filter(AgentFilter::Missing),
        ))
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

/// The fix the server named for a failure: what is wrong, the steps that
/// repair it, and the server's own sentence folded under them.
fn agent_remedy_box(
    state: &State,
    remedy: &Remedy,
    agent_name: &str,
    button: &'static str,
    raw: &str,
    prefix: &str,
) -> Option<El> {
    let kind = remedy.known_kind()?;
    let why = crate::i18n::tr(remedy_why(kind));
    let lead = remedy_lead(kind, remedy, agent_name, button);
    let mut panel = col()
        .key(format!("{prefix}-remedy"))
        .w_full()
        .gap(4.0)
        .child(label(why, 12.0, 600.0, ERROR).key(format!("{prefix}-remedy-why")))
        .child(
            label(lead, 12.0, 450.0, TEXT)
                .wrap_anywhere()
                .key(format!("{prefix}-remedy-lead")),
        );
    let command = remedy_command(kind, remedy);
    if !command.is_empty() {
        let caption = if kind == "plan" {
            "Open in a browser:"
        } else {
            "Run in a terminal:"
        };
        let copied = state.agent_copied.as_deref() == Some(command);
        panel = panel.child(
            row()
                .key(format!("{prefix}-remedy-command"))
                .w_full()
                .gap(6.0)
                .child(label(caption, 11.0, 500.0, MUTED))
                .child(label(command, 11.5, 550.0, GOLD).wrap_anywhere())
                .child(agent_copy_button(
                    &format!("{prefix}-remedy-copy"),
                    command.to_owned(),
                    copied,
                )),
        );
        if !remedy.then.is_empty() {
            let copied = state.agent_copied.as_deref() == Some(remedy.then.as_str());
            panel = panel.child(
                row()
                    .key(format!("{prefix}-remedy-then"))
                    .w_full()
                    .gap(6.0)
                    .child(label("Then type:", 11.0, 500.0, MUTED))
                    .child(label(remedy.then.as_str(), 11.5, 550.0, GOLD))
                    .child(agent_copy_button(
                        &format!("{prefix}-remedy-then-copy"),
                        remedy.then.clone(),
                        copied,
                    )),
            );
        }
    }
    if !raw.is_empty() {
        panel = panel.child(
            label(raw, 11.0, 450.0, MUTED)
                .wrap_anywhere()
                .key(format!("{prefix}-remedy-raw")),
        );
    }
    Some(panel)
}

/// One family of unconfigured presets folded into a single list row.
fn agent_family_row(
    state: &State,
    family: &'static str,
    section: &'static str,
    members: &[ExtAgentRow],
) -> El {
    let selected = state.agent_family_selected.as_deref() == Some(family);
    let title = crate::i18n::localize("Mira".into());
    let count = crate::i18n::fill("{n} agents", &[("n", &members.len().to_string())]);
    let about =
        crate::i18n::localize("Choose a coding agent and a model to connect through Mira.".into());
    let pick = crate::i18n::localize("Pick an agent".into());
    let label_text = format!("{title} \u{00b7} {count}");
    col()
        .key(format!("agent-family-{family}-{section}"))
        .role("button")
        .label(label_text)
        .focusable(true)
        .w_full()
        .padding(12.0)
        .gap(4.0)
        .radius(8.0)
        .fill(if selected {
            color(SELECTED)
        } else {
            color(PANEL)
        })
        .hover_fill(color(WASH))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(title.as_str(), 14.0, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(mono_label(count.as_str(), 10.5, 600.0, GOLD)),
        )
        .child(label(about.as_str(), 12.0, 450.0, MUTED).wrap_anywhere())
        .child(label(pick.as_str(), 11.0, 500.0, GOLD))
        .on_press(move |s: &mut State| s.open_agent_family(family))
}

/// The family's picker: every unconfigured member once, with the press that
/// connects it. A connected member is not repeated here; it has its own row.
fn agent_family_view(state: &State) -> El {
    let Some(family) = state.agent_family_selected.clone() else {
        return agent_detail_view(state);
    };
    let members = state.agent_family_members(&family);
    let title = crate::i18n::localize("Mira".into());
    let lead = crate::i18n::localize("Choose an agent to run through Mira".into());
    let count = crate::i18n::fill("{n} agents", &[("n", &members.len().to_string())]);
    let any_busy = state.agent_busy.is_some();
    let mut panel = col()
        .key("agent-family-detail")
        .min_h(0.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .gap(10.0)
        .child(label(title.as_str(), 16.0, 650.0, TEXT))
        .child(label(lead.as_str(), 12.0, 450.0, MUTED).wrap_anywhere())
        .child(mono_label(count.as_str(), 11.0, 500.0, MUTED));
    for member in &members {
        let name = member.name.clone();
        let stage = crate::app::agent_stage(member);
        let section = crate::app::agent_section(member);
        let busy_here = state.agent_busy.as_deref() == Some(member.name.as_str());
        let mut card = col()
            .key(format!("agent-family-member-{}", member.name))
            .w_full()
            .padding(10.0)
            .gap(4.0)
            .radius(8.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .child(
                        label(member.name.as_str(), 13.0, 600.0, TEXT)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(label(member.kind.as_str(), 10.5, 500.0, MUTED)),
            );
        if !member.description.is_empty() {
            card =
                card.child(label(member.description.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
        }
        if !member.probe_detail.is_empty() {
            card =
                card.child(label(member.probe_detail.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
        }
        if let Some(failed) = state.agent_failed.get(member.name.as_str()) {
            let text = if let Some(remedy) = failed.remedy.as_ref()
                && let Some(kind) = remedy.known_kind()
            {
                format!(
                    "{} \u{00b7} {}",
                    crate::i18n::tr(failed.kind.label()),
                    crate::i18n::tr(remedy_why(kind))
                )
            } else {
                crate::i18n::tr(failed.kind.label())
            };
            card = card.child(label(text, 11.0, 550.0, ERROR).wrap_anywhere());
        }
        let mut actions = row()
            .key(format!("agent-family-actions-{}", member.name))
            .w_full()
            .gap(8.0)
            .child(caption_button(
                &format!("agent-family-open-{}", member.name),
                "Details",
                true,
                {
                    let name = name.clone();
                    move |s: &mut State| s.open_agent(&name)
                },
            ));
        let main_key = if section == "missing" {
            format!("agent-family-install-{}", member.name)
        } else {
            format!("agent-family-connect-{}", member.name)
        };
        if section == "missing" || stage == "install" {
            actions = actions.child(button(&main_key, "Install", true, true, {
                let name = name.clone();
                move |s: &mut State| s.open_agent(&name)
            }));
        } else if stage == "unauthorized" {
            actions = actions.child(button(&main_key, "Sign-in needed", true, false, |_| {}));
        } else if stage == "building" {
            actions = actions.child(button(&main_key, "Building...", true, false, |_| {}));
        } else if busy_here {
            actions = actions.child(button(&main_key, "Connecting...", true, false, |_| {}));
        } else if matches!(stage, "add" | "off") {
            actions = actions.child(button(&main_key, "Connect", true, !any_busy, {
                let name = name.clone();
                move |s: &mut State| s.connect_agent_member(&name)
            }));
        } else if stage == "stale" {
            actions = actions.child(button(&main_key, "Upgrade connection", true, true, {
                let name = name.clone();
                move |s: &mut State| s.open_agent(&name)
            }));
        }
        card = card.child(actions);
        panel = panel.child(card);
    }
    if members.is_empty() {
        panel = panel.child(label("No agent answers this question.", 12.0, 450.0, MUTED));
    }
    panel
}

/// One agent in the list: who it is, how it is doing, and the one thing to
/// do about it now. Clicking it opens the sheet beside the list.
fn agent_row(state: &State, agent: &ExtAgentRow) -> El {
    let selected = state.agent_selected.as_deref() == Some(agent.name.as_str());
    let name = agent.name.clone();
    let (state_label, state_ink) = if crate::app::agent_stage(agent) == "stale" {
        ("upgrade available", GOLD)
    } else if agent.enabled {
        ("enabled", GREEN)
    } else {
        ("disabled", MUTED)
    };
    let (probe_label, probe_ink) = match agent.probe_status.as_str() {
        "ready" | "ok" => ("ready", GREEN),
        "unready" | "error" => ("unready", ERROR),
        "missing" => ("not installed", ERROR),
        other if !other.is_empty() => (other, MUTED),
        _ => ("", MUTED),
    };
    let origin = if agent.builtin {
        "builtin"
    } else if agent.configured {
        "configured"
    } else {
        "preset"
    };
    let mut panel = col()
        .key(format!("agent-{}", agent.name))
        .role("button")
        .label(agent.name.as_str())
        .focusable(true)
        .w_full()
        .padding(12.0)
        .gap(4.0)
        .radius(8.0)
        .fill(if selected {
            color(SELECTED)
        } else {
            color(PANEL)
        })
        .hover_fill(color(WASH))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(agent.name.as_str(), 14.0, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(agent.kind.as_str(), 10.5, 500.0, MUTED))
                .child(label(state_label, 10.5, 600.0, state_ink))
                .child(label(probe_label, 10.5, 600.0, probe_ink)),
        )
        .child(label(agent.description.as_str(), 12.0, 450.0, MUTED).wrap_anywhere())
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(label(origin, 10.5, 450.0, MUTED))
                .child(label(
                    agent.machine.as_deref().unwrap_or("this computer"),
                    10.5,
                    450.0,
                    MUTED,
                ))
                .child(label(
                    if agent.has_api_key { "key saved" } else { "" },
                    10.5,
                    450.0,
                    MUTED,
                ))
                .child(label(
                    if agent.test_running { "testing" } else { "" },
                    10.5,
                    500.0,
                    GOLD,
                )),
        );
    if !agent.probe_detail.is_empty() {
        panel = panel.child(label(agent.probe_detail.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
    }
    let active = state.agent_busy.as_deref() == Some(agent.name.as_str());
    if let Some(failed) = state.agent_failed.get(agent.name.as_str()) {
        let text = if let Some(remedy) = failed.remedy.as_ref()
            && let Some(kind) = remedy.known_kind()
        {
            format!(
                "{} \u{00b7} {}",
                crate::i18n::tr(failed.kind.label()),
                crate::i18n::tr(remedy_why(kind))
            )
        } else {
            crate::i18n::tr(failed.kind.label())
        };
        panel = panel.child(label(text, 11.0, 550.0, ERROR).wrap_anywhere());
    } else if let Some(ok) = agent.last_test_ok
        && !agent.test_running
        && !active
    {
        let mut text = agent_last_test_title(ok, agent.last_test_at_ms, crate::clock::now_ms());
        if !ok
            && let Some(remedy) = agent.last_test_remedy.as_ref()
            && let Some(kind) = remedy.known_kind()
        {
            text = format!("{text} \u{00b7} {}", crate::i18n::tr(remedy_why(kind)));
        }
        panel =
            panel.child(label(text, 11.0, 500.0, if ok { MUTED } else { ERROR }).wrap_anywhere());
    }
    if crate::app::agent_install_running(agent) {
        panel = panel.child(label("installing", 10.5, 500.0, GOLD));
    } else if let Some(operation) = agent
        .installation
        .as_ref()
        .and_then(|installation| installation.operation.as_ref())
        && operation.state == "failed"
    {
        panel = panel.child(label("install failed", 10.5, 500.0, ERROR));
    }
    panel.on_press(move |s: &mut State| s.open_agent(&name))
}

struct AgentModelOption {
    value: String,
    provider: Option<String>,
    label: String,
    selected: bool,
}

fn agent_models(state: &State, agent: &ExtAgentRow, current: &str) -> Vec<AgentModelOption> {
    if agent.model_source != "raven" {
        return agent
            .model_choices
            .iter()
            .map(|choice| AgentModelOption {
                value: choice.value.clone(),
                provider: None,
                label: if choice.name.is_empty() {
                    choice.value.clone()
                } else {
                    choice.name.clone()
                },
                selected: choice.value == current,
            })
            .collect();
    }
    let mut options = Vec::new();
    for provider in role_providers(state, "chat") {
        let held = current
            .split_once('/')
            .filter(|(slug, _)| {
                slug.replace('-', "_")
                    .eq_ignore_ascii_case(&provider.slug.replace('-', "_"))
            })
            .map(|(_, model)| model);
        for value in role_offered_models(provider, "text", held) {
            options.push(AgentModelOption {
                selected: held == Some(value.as_str()),
                label: format!("{} / {value}", provider.name),
                provider: Some(provider.slug.clone()),
                value,
            });
        }
    }
    options
}

/// The sheet of one agent: what it is good at, the key it needs, and the
/// one action its state calls for.
fn agent_detail_view(state: &State) -> El {
    let Some(name) = state.agent_selected.clone() else {
        return col()
            .grow(1.0)
            .center()
            .child(label("Select an agent", 14.0, 500.0, MUTED));
    };
    let Some(agent) = state
        .extagents_rows
        .as_ref()
        .and_then(|agents| agents.iter().find(|agent| agent.name == name))
    else {
        return col().grow(1.0).center().child(label(
            state
                .agent_failed
                .get(&name)
                .map(|failed| failed.detail.as_str())
                .unwrap_or("This agent is not on the roster any more."),
            13.0,
            500.0,
            MUTED,
        ));
    };
    let active = state.agent_busy.as_deref() == Some(name.as_str());
    let testing = active && state.agent_test.is_some();
    let busy = state.agent_busy.is_some() || agent.building || agent.test_running;
    let stage = crate::app::agent_stage(agent);
    let origin = if agent.builtin {
        "built-in"
    } else if agent.configured {
        "on the roster"
    } else if agent.vendored {
        "found on this computer"
    } else {
        "offered, not taken yet"
    };
    let form = state.agent_form.as_ref().filter(|form| form.name == name);
    let mut panel = col()
        .key("agent-detail")
        .min_h(0.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .gap(10.0)
        .child(label(agent.name.as_str(), 16.0, 650.0, TEXT))
        .child(
            row()
                .w_full()
                .gap(10.0)
                .child(label(agent.kind.as_str(), 11.0, 500.0, MUTED))
                .child(label(origin, 11.0, 500.0, MUTED))
                .child(label(
                    agent.machine.as_deref().unwrap_or("this computer"),
                    11.0,
                    500.0,
                    MUTED,
                ))
                .child(label(
                    if agent.enabled { "enabled" } else { "disabled" },
                    11.0,
                    600.0,
                    if agent.enabled { GREEN } else { MUTED },
                )),
        );
    if !agent.probe_detail.is_empty() {
        panel = panel.child(label(agent.probe_detail.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
    }
    if agent.builtin || stage == "stale" {
        panel = panel.child(
            col()
                .key("agent-field-description")
                .gap(3.0)
                .child(label("What it is good at", 11.0, 500.0, MUTED))
                .child(label(agent.description.as_str(), 12.0, 450.0, TEXT).wrap_anywhere()),
        );
    } else if let Some(form) = form {
        let description = text_input(&form.description, TextStyle::new(12.5, 450.0).lh(18.0))
            .key("agent-description")
            .label(crate::i18n::tr("What it is good at"))
            .w_full()
            .h(64.0)
            .px(9.0)
            .color(color(TEXT))
            .placeholder("What this agent is good at", color(MUTED))
            .on_edit(|s: &mut State| {
                &mut s
                    .agent_form
                    .as_mut()
                    .expect("the agent sheet is open")
                    .description
            });
        panel = panel.child(
            col()
                .key("agent-field-description")
                .gap(3.0)
                .child(label("What it is good at", 11.0, 500.0, MUTED))
                .child(description)
                .child(
                    label(
                        "Raven reads this when it decides what to hand this agent.",
                        11.0,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    if stage == "stale" {
        let target = agent.upgrade_to.as_deref().unwrap_or_default();
        panel = panel.child(
            label(
                format!(
                    "This preset moved from {} to {target}. Upgrade to reconnect.",
                    agent.kind
                ),
                12.0,
                550.0,
                GOLD,
            )
            .wrap_anywhere(),
        );
    } else if stage == "unauthorized" {
        panel = panel.child(
            label(
                "Sign in to this agent, then use Test to check the connection.",
                12.0,
                550.0,
                GOLD,
            )
            .wrap_anywhere(),
        );
    } else if agent.model_source != "fixed" {
        let current = state.agent_model(agent).unwrap_or_default();
        let choices = agent_models(state, agent, current);
        let shown = choices
            .iter()
            .find(|c| c.selected)
            .map(|c| c.label.as_str())
            .unwrap_or(current);
        let changing = busy || state.agent_menu_pending.contains(&name);
        let mut line = row().w_full().gap(8.0).child(
            label(
                if shown.is_empty() {
                    "The agent's own default"
                } else {
                    shown
                },
                12.0,
                450.0,
                TEXT,
            )
            .grow(1.0)
            .truncate(),
        );
        if !current.is_empty() {
            line = line.child(caption_button(
                "agent-model-clear",
                "Use the agent's own",
                !changing,
                {
                    let name = name.clone();
                    move |s: &mut State| s.set_agent_model(&name, None)
                },
            ));
        }
        if choices.is_empty() && agent.model_source == "raven" && !state.model_busy {
            line = line.child(
                label(
                    "No connected providers offer a text model.",
                    11.0,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            );
        }
        if !choices.is_empty() {
            line = line.child(caption_button(
                "agent-model-toggle",
                if state.agent_model_open {
                    "Done"
                } else {
                    "Change"
                },
                true,
                State::toggle_agent_model_list,
            ));
        }
        let mut heading = row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(label("Model", 11.0, 500.0, MUTED).grow(1.0));
        if agent.model_source == "agent" && agent.kind == "acp" {
            let pending = state.agent_menu_pending.contains(&name);
            heading = heading.child(caption_button(
                "agent-model-refresh",
                if pending {
                    "Refreshing..."
                } else {
                    "Refresh models"
                },
                !changing,
                |s: &mut State| s.refresh_agent_models(true),
            ));
        }
        let mut model_box = col()
            .key("agent-field-model")
            .gap(4.0)
            .child(heading)
            .child(line);
        if let Some(detail) = state.agent_menu_error.get(&name) {
            model_box = model_box.child(
                label(
                    if detail.is_empty() {
                        "Could not refresh models."
                    } else {
                        detail
                    },
                    11.5,
                    450.0,
                    ERROR,
                )
                .wrap_anywhere(),
            );
        }
        if state.agent_model_open {
            let mut list = col()
                .key("agent-model-list")
                .w_full()
                .max_h(200.0)
                .scroll(ScrollSpec::default())
                .gap(4.0);
            for choice in choices {
                let value = choice.value;
                let title = choice.label;
                let selected = choice.selected;
                let provider = choice.provider;
                let key = provider
                    .as_ref()
                    .map(|slug| format!("agent-model-{slug}-{value}"))
                    .unwrap_or_else(|| format!("agent-model-{value}"));
                list = list.child(
                    row()
                        .w_full()
                        .gap(8.0)
                        .child(
                            label(title.as_str(), 12.0, 450.0, TEXT)
                                .grow(1.0)
                                .truncate(),
                        )
                        .child(caption_button(
                            &key,
                            if selected { "Selected" } else { "Use" },
                            !selected && !changing,
                            {
                                let name = name.clone();
                                let value = value.clone();
                                move |s: &mut State| {
                                    s.pick_agent_model(&name, Some(value.clone()), provider.clone())
                                }
                            },
                        )),
                );
            }
            model_box = model_box.child(list);
        }
        panel = panel.child(model_box);
    } else {
        panel = panel.child(
            col()
                .key("agent-field-model")
                .gap(3.0)
                .child(label("Model", 11.0, 500.0, MUTED))
                .child(
                    label(
                        "The agent runs on the model it ships with.",
                        12.0,
                        450.0,
                        TEXT,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    if agent.kind == "acp"
        && (agent.configured || agent.vendored || agent.builtin)
        && !matches!(stage, "stale" | "unauthorized")
        && (!agent.effort_choices.is_empty() || agent.effort.is_some())
    {
        let enabled = !busy && !state.agent_menu_pending.contains(&name);
        let mut choices = row().w_full().wrap().gap(5.0);
        for (i, choice) in std::iter::once(None)
            .chain(
                agent
                    .effort_choices
                    .iter()
                    .filter(|c| !c.value.is_empty())
                    .map(Some),
            )
            .enumerate()
        {
            let title = choice.map_or("Use the agent's own", |c| {
                if c.name.is_empty() { &c.value } else { &c.name }
            });
            let value = choice.map(|c| c.value.clone());
            let selected = value == agent.effort;
            let owner = name.clone();
            choices = choices.child(button(
                &format!("agent-effort-{i}"),
                title,
                selected,
                enabled,
                move |s: &mut State| s.set_agent_effort(&owner, value.clone()),
            ));
        }
        let mut effort = col().key("agent-field-effort").gap(5.0).child(label(
            "Reasoning effort",
            11.0,
            500.0,
            MUTED,
        ));
        if let Some(value) = &agent.effort
            && !agent.effort_choices.iter().any(|c| &c.value == value)
        {
            effort = effort.child(label(value, 12.0, 500.0, TEXT).wrap_anywhere());
        }
        panel = panel.child(effort.child(choices));
    }
    if stage == "add"
        && let Some(form) = form
    {
        let mut where_box = col()
            .key("agent-field-where")
            .gap(4.0)
            .child(label("Runs on", 11.0, 500.0, MUTED));
        let mut chips = row().key("agent-where-chips").w_full().gap(6.0);
        chips = chips.child(cron_chip(
            "agent-where-local",
            "This computer",
            form.machine.is_empty(),
            |s: &mut State| s.set_agent_machine(""),
        ));
        if let Some(machines) = &state.machines {
            for machine in machines {
                let id = machine.id.clone();
                chips = chips.child(cron_chip(
                    &format!("agent-where-{}", machine.id),
                    &machine.name,
                    form.machine == machine.id,
                    move |s: &mut State| s.set_agent_machine(&id),
                ));
            }
        }
        where_box = where_box.child(chips);
        if !form.machine.is_empty() {
            let cwd = text_input(&form.cwd, TextStyle::new(12.5, 450.0))
                .key("agent-where-cwd")
                .label(crate::i18n::tr("Working directory"))
                .single_line()
                .w_full()
                .h(32.0)
                .px(9.0)
                .color(color(TEXT))
                .placeholder("/data/alice/projects", color(MUTED))
                .on_edit(|s: &mut State| {
                    &mut s.agent_form.as_mut().expect("the agent sheet is open").cwd
                });
            where_box = where_box.child(cwd);
        }
        panel = panel.child(where_box);
    }
    if agent.kind == "openai"
        && stage != "stale"
        && let Some(form) = form
    {
        let key = text_input(&form.api_key, TextStyle::new(12.5, 450.0))
            .key("agent-api-key")
            .label(crate::i18n::tr("API key"))
            .single_line()
            .w_full()
            .h(32.0)
            .px(9.0)
            .color(color(TEXT))
            .secure()
            .placeholder(
                if agent.has_api_key {
                    "Already set"
                } else {
                    "The key this agent uses"
                },
                color(MUTED),
            )
            .on_edit(|s: &mut State| {
                &mut s
                    .agent_form
                    .as_mut()
                    .expect("the agent sheet is open")
                    .api_key
            });
        panel = panel.child(
            col()
                .key("agent-field-key")
                .gap(3.0)
                .child(label("API key", 11.0, 500.0, MUTED))
                .child(key)
                .child(
                    label(
                        "The key is never read back: it travels once, in the write that sets it.",
                        11.0,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    if crate::app::agent_install_running(agent) {
        let operation = agent
            .installation
            .as_ref()
            .and_then(|installation| installation.operation.as_ref());
        let mut line = col().key("agent-install-running").gap(3.0).child(label(
            "Installing...",
            12.0,
            600.0,
            GOLD,
        ));
        if let Some(operation) = operation
            && !operation.detail.is_empty()
        {
            line = line.child(label(operation.detail.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
        }
        panel = panel.child(line);
    } else if let Some(operation) = agent
        .installation
        .as_ref()
        .and_then(|installation| installation.operation.as_ref())
        && operation.state == "failed"
    {
        panel = panel.child(
            col()
                .key("agent-install-failed")
                .gap(3.0)
                .child(label("The install did not finish.", 12.0, 600.0, ERROR))
                .child(label(operation.detail.as_str(), 11.5, 450.0, MUTED).wrap_anywhere()),
        );
    }
    let mut actions = row().key("agent-actions").w_full().flex_wrap().gap(8.0);
    let typed_key = form.is_some_and(|f| !f.api_key.text.trim().is_empty());
    let key_connect = agent.kind == "openai" && stage == "off" && (!agent.has_api_key || typed_key);
    if key_connect {
        actions = actions.child(button(
            "agent-connect",
            "Save key and connect",
            true,
            !busy && typed_key,
            State::connect_with_key,
        ));
    } else if crate::app::agent_can_install(agent) {
        actions = actions.child(button("agent-install", "Install", true, !busy, {
            let name = name.clone();
            move |s: &mut State| s.install_agent(&name)
        }));
    } else if stage == "add" {
        actions = actions.child(button(
            "agent-connect",
            "Connect",
            true,
            !busy && (agent.kind != "openai" || typed_key),
            State::connect_agent,
        ));
    } else if stage == "live" {
        actions = actions.child(button("agent-disconnect", "Disconnect", false, !busy, {
            let name = name.clone();
            move |s: &mut State| s.toggle_agent(&name, false)
        }));
    } else if stage == "stale" {
        if state.agent_upgrade_ask.is_some() {
            panel = panel.child(col().key("agent-upgrade-confirm").gap(6.0)
                .child(label("This removes the old connection before adding the new preset. Existing sessions and custom settings may be lost. If setup fails, you will need to reconnect.", 12.0, 500.0, ERROR).wrap_anywhere())
                .child(row().gap(8.0)
                    .child(button("agent-upgrade-cancel", "Cancel", false, true, |s: &mut State| s.agent_upgrade_ask = None))
                    .child(button("agent-upgrade-accept", "Replace connection", true, !busy, State::confirm_agent_upgrade))));
        } else {
            actions = actions.child(button(
                "agent-upgrade",
                "Upgrade connection",
                true,
                !busy && !crate::app::agent_install_running(agent),
                State::ask_agent_upgrade,
            ));
        }
    } else if stage == "off" {
        actions = actions.child(button("agent-connect", "Connect", true, !busy, {
            let name = name.clone();
            move |s: &mut State| s.toggle_agent(&name, true)
        }));
    }
    if !agent.builtin {
        // A preset that is not on the roster yet has no row to write: the
        // Connect carries the description and the key with it.
        if (agent.configured || agent.vendored) && stage != "stale" && !key_connect {
            let changed = form.is_some_and(|form| {
                form.description.text.trim() != form.saved_description
                    || !form.api_key.text.trim().is_empty()
            });
            actions = actions.child(button(
                "agent-save",
                "Save",
                false,
                !busy && changed,
                State::save_agent,
            ));
        }
        if testing || agent.test_running {
            let can_stop = state.agent_busy.is_none()
                || (testing
                    && matches!(
                        state.agent_test,
                        Some(crate::app::AgentTestControl::Running(_))
                    ));
            actions = actions.child(button("agent-test-stop", "Stop", false, can_stop, {
                let name = name.clone();
                move |s: &mut State| s.cancel_agent_test(&name)
            }));
        } else if stage != "stale" {
            let source = crate::app::agent_source(agent);
            actions = actions.child(button("agent-test", "Test", false, !busy, {
                let name = name.clone();
                move |s: &mut State| s.test_agent(&name, source)
            }));
        }
    }
    panel = panel.child(actions);
    if let Some(ok) = agent.last_test_ok
        && !agent.test_running
        && !active
        && !state.agent_failed.contains_key(&name)
    {
        let title = agent_last_test_title(ok, agent.last_test_at_ms, crate::clock::now_ms());
        panel = panel.child(
            label(title, 11.5, 600.0, if ok { GREEN } else { ERROR }).key("agent-last-test"),
        );
        if ok {
            if let Some(detail) = &agent.last_test_detail
                && !detail.is_empty()
            {
                panel = panel.child(label(detail, 11.5, 450.0, MUTED).wrap_anywhere());
            }
        } else {
            let press = agent_test_press_label(agent);
            let button_word = if press.is_empty() { "Retry" } else { press };
            let detail = agent.last_test_detail.as_deref().unwrap_or("");
            if let Some(remedy) = agent.last_test_remedy.as_ref()
                && let Some(boxed) =
                    agent_remedy_box(state, remedy, &name, button_word, detail, "agent")
            {
                panel = panel.child(boxed);
            } else if !detail.is_empty() {
                panel = panel.child(label(detail, 11.5, 450.0, MUTED).wrap_anywhere());
            }
            if matches!(press, "Test again" | "Test") && !agent.builtin {
                let source = crate::app::agent_source(agent);
                let owner = name.clone();
                panel = panel.child(button(
                    "agent-test-again",
                    press,
                    true,
                    !busy,
                    move |s: &mut State| s.test_agent(&owner, source),
                ));
            }
        }
    } else if agent.last_test_ok.is_none()
        && !agent.test_running
        && !active
        && !agent.builtin
        && agent.enabled
        && !state.agent_failed.contains_key(&name)
    {
        panel = panel.child(label("Never tested", 11.5, 500.0, MUTED).key("agent-test-never"));
    }
    if !agent.builtin && state.agent_upgrade_ask.is_none() {
        if state.agent_remove_ask.as_deref() == Some(name.as_str()) {
            panel = panel.child(
                row()
                    .key("agent-remove-confirm")
                    .w_full()
                    .gap(8.0)
                    .child(
                        label("Take this agent off the roster?", 11.5, 600.0, ERROR)
                            .grow(1.0)
                            .wrap_anywhere(),
                    )
                    .child(caption_button(
                        "agent-remove-cancel",
                        "Cancel",
                        true,
                        State::cancel_remove_agent,
                    ))
                    .child(caption_button(
                        "agent-remove-confirm",
                        "Remove",
                        true,
                        State::confirm_remove_agent,
                    )),
            );
        } else {
            panel = panel.child(row().key("agent-remove").w_full().child(caption_button(
                "agent-remove-ask",
                "Remove",
                !busy && agent.configured,
                {
                    let name = name.clone();
                    move |s: &mut State| s.ask_remove_agent(&name)
                },
            )));
        }
    }
    if agent.building {
        panel = panel.child(label("Building...", 11.5, 500.0, GOLD));
    } else if crate::app::agent_can_build(agent) {
        panel = panel.child(caption_button("agent-build", "Check build", !busy, {
            let name = name.clone();
            move |s: &mut State| s.build_agent(&name)
        }));
    }
    if active {
        panel = panel.child(
            label(
                state.agent_busy_note.as_deref().unwrap_or("Working..."),
                11.5,
                500.0,
                GOLD,
            )
            .wrap_anywhere(),
        );
    }
    if let Some(failed) = state.agent_failed.get(name.as_str()) {
        let mut block = col().key("agent-refusal").w_full().gap(4.0).child(label(
            "That did not work:",
            12.0,
            600.0,
            ERROR,
        ));
        if let Some(remedy) = failed.remedy.as_ref()
            && let Some(boxed) = agent_remedy_box(
                state,
                remedy,
                &name,
                failed.kind.action(),
                failed.detail.as_str(),
                "agent-refusal",
            )
        {
            block = block.child(boxed);
        } else {
            block = block.child(label(failed.detail.as_str(), 12.0, 450.0, ERROR).wrap_anywhere());
        }
        block = block.child(caption_button(
            "agent-hand-raven",
            "Hand it to Raven",
            true,
            {
                let name = name.clone();
                let detail = failed.detail.clone();
                move |s: &mut State| s.hand_to_raven(&name, &detail)
            },
        ));
        panel = panel.child(block);
    }
    panel
}

/// The link's dot: only there when there is something to say, as on an
/// agent card -- a link that is up, down, or in error.
fn machine_led(machine: &MachineRow) -> El {
    let ink = match machine.state.as_str() {
        "connected" | "idle" => GREEN,
        "lost" => GOLD,
        "error" => ERROR,
        _ => RULE,
    };
    el().size(7.0, 7.0).radius(3.5).fill(color(ink))
}

/// How the machine's link is doing, in one line.
fn machine_state_line(machine: &MachineRow) -> String {
    match machine.state.as_str() {
        "connected" => {
            crate::i18n::fill("{n} agents running", &[("n", &machine.agents.to_string())])
        }
        "idle" => "Link up, no agent running".into(),
        "lost" => {
            if machine.detail.is_empty() {
                "Link down; agents wait".into()
            } else {
                machine.detail.clone()
            }
        }
        "error" => {
            if machine.detail.is_empty() {
                "Error".into()
            } else {
                machine.detail.clone()
            }
        }
        _ => {
            if machine.transport == "local" {
                "This computer".into()
            } else {
                "Not connected; the link opens when work is sent".into()
            }
        }
    }
}

/// The node's line: what is on the machine, and whether it is this Raven's
/// own code, which a dispatch there needs.
fn machine_node_line(machine: &MachineRow) -> String {
    if machine
        .install
        .as_ref()
        .is_some_and(|install| install.running)
    {
        return "Installing the node".into();
    }
    if machine.transport == "local" {
        return "This computer".into();
    }
    if machine.node_current {
        return crate::i18n::fill(
            "Node {v}",
            &[("v", machine.node_version.as_deref().unwrap_or(""))],
        );
    }
    if let Some(version) = machine.node_version.as_deref().filter(|v| !v.is_empty()) {
        return crate::i18n::fill("Node {v}, needs updating", &[("v", version)]);
    }
    "Node not installed".into()
}

/// Which agent entries run on the machine: the connected ones, then the
/// switched-off ones, which still hold the machine for an add.
fn machine_agents_line(machine: &MachineRow) -> String {
    let mut names = machine.agents_here.clone();
    for name in &machine.agents_off_here {
        names.push(crate::i18n::fill(
            "{name} (switched off)",
            &[("name", name)],
        ));
    }
    if names.is_empty() {
        return "No agent connected here yet".into();
    }
    crate::i18n::fill(
        "{n} on this machine: {names}",
        &[
            ("n", &names.len().to_string()),
            ("names", &names.join(", ")),
        ],
    )
}

/// Why a machine was not registered, as the page says it: the reader's own
/// words for the kind, with the server's sentence under it.
fn machine_reason_line(reason: &str) -> &'static str {
    match reason {
        "unreachable" => {
            "The machine could not be reached: check the address and port, and that the machine is on."
        }
        "login" => "The machine refused the login: check the user name and the key or password.",
        "prompt" => {
            "The machine asked for something the kept password does not answer, so the password was not sent."
        }
        "hostkey" => {
            "The machine's host key differs from the one on record: check the machine, then take the old line out of ~/.ssh/known_hosts."
        }
        "timeout" => {
            "The machine did not answer in time: check that it is on and that the port is open."
        }
        "nossh" => "ssh is not installed on this computer: install OpenSSH, then try again.",
        "platform" => {
            "This computer is Windows, where registering with a password is not available: pick a key instead."
        }
        "duplicate" => {
            "That id is taken: pick another, or remove the machine listed under it first."
        }
        "registry" => "The registry file cannot be changed: fix it first, as the line below says.",
        _ => "A field is missing or cannot be used: see the line below.",
    }
}

/// One machine in the list: who it is, how its link is doing, and the one
/// thing to do about it now.
fn machine_card(state: &State, machine: &MachineRow) -> El {
    let selected = state.machine_selected.as_deref() == Some(machine.id.as_str());
    let id = machine.id.clone();
    let installing = machine
        .install
        .as_ref()
        .is_some_and(|install| install.running);
    let needs_node = machine.transport == "ssh" && !machine.node_current && !installing;
    let mut card = col()
        .key(format!("machine-{}", machine.id))
        .w_full()
        .padding(12.0)
        .gap(5.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(machine.name.as_str(), 14.0, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(machine_led(machine)),
        )
        .child(label(machine.id.as_str(), 11.0, 450.0, MUTED).truncate())
        .child(label(machine_node_line(machine).as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
    if machine.transport == "ssh" {
        card = card.child(
            label(machine_agents_line(machine).as_str(), 11.5, 450.0, MUTED).wrap_anywhere(),
        );
    }
    let said = state
        .machine_failed
        .get(machine.id.as_str())
        .cloned()
        .unwrap_or_else(|| machine_state_line(machine));
    let bad = state.machine_failed.contains_key(machine.id.as_str()) || machine.state == "error";
    card = card
        .child(label(said.as_str(), 11.5, 500.0, if bad { ERROR } else { MUTED }).wrap_anywhere());
    if needs_node {
        let install_id = machine.id.clone();
        card = card.child(button(
            &format!("machine-install-{}", machine.id),
            if machine.node_version.is_some() {
                "Update node"
            } else {
                "Install node"
            },
            false,
            !state.machines_busy,
            move |s: &mut State| s.install_machine_node(&install_id, ""),
        ));
    }
    card.on_press(move |s: &mut State| s.select_machine(&id))
}

/// The register form: the fields that reach a machine once and write it.
fn machine_form_view(state: &State) -> El {
    let Some(form) = &state.machine_form else {
        return col()
            .grow(1.0)
            .center()
            .child(label("Select a machine", 14.0, 500.0, MUTED));
    };
    let busy = state.machines_busy;
    let field = |key: &'static str, title: &'static str, input: El| {
        col()
            .key(key)
            .gap(3.0)
            .child(label(title, 11.0, 500.0, MUTED))
            .child(input)
    };
    let name = text_input(&form.name, TextStyle::new(12.5, 450.0))
        .key("machine-form-name")
        .label(crate::i18n::tr("Name"))
        .single_line()
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("GPU box 1", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .name
        });
    let id = text_input(&form.id, TextStyle::new(12.5, 450.0))
        .key("machine-form-id")
        .label(crate::i18n::tr("Id"))
        .single_line()
        .w(180.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("gpu1", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .id
        });
    let host = text_input(&form.host, TextStyle::new(12.5, 450.0))
        .key("machine-form-host")
        .label(crate::i18n::tr("Address"))
        .single_line()
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("203.0.113.7", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .host
        });
    let port = text_input(&form.port, TextStyle::new(12.5, 450.0))
        .key("machine-form-port")
        .label(crate::i18n::tr("Port"))
        .single_line()
        .w(120.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("22", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .port
        });
    let user = text_input(&form.user, TextStyle::new(12.5, 450.0))
        .key("machine-form-user")
        .label(crate::i18n::tr("User"))
        .single_line()
        .w(180.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("alice", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .user
        });
    let key = text_input(&form.key, TextStyle::new(12.5, 450.0))
        .key("machine-form-key")
        .label(crate::i18n::tr("Private key path"))
        .single_line()
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("~/.ssh/id_ed25519", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .key
        });
    let password = text_input(&form.password, TextStyle::new(12.5, 450.0))
        .key("machine-form-password")
        .label(crate::i18n::tr("Password"))
        .single_line()
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("the account's password", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .password
        });
    let paths = text_input(&form.paths, TextStyle::new(12.5, 450.0).lh(18.0))
        .key("machine-form-paths")
        .label(crate::i18n::tr("Work directories"))
        .w_full()
        .h(64.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("/data/alice/projects", color(MUTED))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .paths
        });
    let auth = row()
        .key("machine-form-auth")
        .gap(6.0)
        .child(cron_chip(
            "machine-form-auth-key",
            "Key",
            !form.password_auth,
            |s: &mut State| s.set_machine_auth(false),
        ))
        .child(cron_chip(
            "machine-form-auth-password",
            "Password",
            form.password_auth,
            |s: &mut State| s.set_machine_auth(true),
        ));
    let mut panel = col()
        .key("machine-form")
        .w_full()
        .gap(10.0)
        .child(label("Register a machine", 15.0, 600.0, TEXT))
        .child(
            label(
                "An ssh login, with a key or with a password. The machine's host key is recorded at the first contact and checked after.",
                12.0,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        )
        .child(field("machine-field-name", "Name", name))
        .child(field("machine-field-id", "Id", id))
        .child(field("machine-field-host", "Address", host))
        .child(
            row()
                .w_full()
                .gap(10.0)
                .child(field("machine-field-port", "Port", port))
                .child(field("machine-field-user", "User", user)),
        )
        .child(field("machine-field-auth", "Login", auth));
    if form.password_auth {
        panel = panel.child(field("machine-field-password", "Password", password));
        panel = panel.child(
            label(
                "The password is kept on this computer and handed to ssh on every connection: never on a command line, never in a log.",
                11.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    } else {
        panel = panel.child(field("machine-field-key", "Private key path", key));
        panel = panel.child(
            label(
                "Only the path is stored. The key never leaves this computer.",
                11.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
        panel = panel.child(machine_local_keys(state));
    }
    panel = panel.child(field("machine-field-paths", "Work directories", paths));
    if let Some(reason) = &state.machine_add_reason {
        panel = panel.child(
            col()
                .key("machine-form-refusal")
                .gap(4.0)
                .child(label(machine_reason_line(reason), 12.0, 500.0, ERROR).wrap_anywhere())
                .child(
                    label(
                        state.machine_add_detail.as_deref().unwrap_or(""),
                        11.5,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    panel.child(
        row()
            .w_full()
            .gap(8.0)
            .child(button(
                "machine-form-submit",
                "Reach it once and register",
                true,
                !busy,
                State::submit_machine,
            ))
            .child(button(
                "machine-form-cancel",
                "Cancel",
                false,
                !busy,
                State::close_machine_form,
            )),
    )
}

/// The keys on this computer the register form offers. One of them is
/// already in the field: the first one the server named.
fn machine_local_keys(state: &State) -> El {
    let mut panel = col().key("machine-local-keys").w_full().gap(4.0);
    if state.local_keys.is_empty() {
        return panel.child(
            label(
                "This computer has no private key to offer. The password login is the other way in.",
                11.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    panel = panel.child(label("Keys on this computer", 11.0, 500.0, MUTED));
    for key in &state.local_keys {
        let path = key.clone();
        let chosen = state
            .machine_form
            .as_ref()
            .is_some_and(|form| form.key.text == *key);
        panel = panel.child(
            row()
                .key(format!("machine-key-{key}"))
                .role("button")
                .label(key.as_str())
                .focusable(true)
                .w_full()
                .gap(8.0)
                .px(8.0)
                .h(26.0)
                .radius(5.0)
                .fill(if chosen {
                    color(WASH)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(WASH))
                .child(label(key.as_str(), 11.5, 450.0, TEXT).grow(1.0).truncate())
                .on_press(move |s: &mut State| s.choose_local_key(&path)),
        );
    }
    panel
}

/// The presets a machine's node can start, and where each already runs.
/// The machine sheet is where a reader connects an agent on it, so the
/// presets are read the first time this section opens.
fn machine_presets_view(state: &State, machine: &MachineRow) -> El {
    let mut panel = col().key("machine-presets").w_full().gap(6.0);
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(
                label("Connect an agent on this machine", 12.5, 600.0, TEXT)
                    .grow(1.0)
                    .wrap_anywhere(),
            )
            .child(caption_button(
                "machine-presets-toggle",
                if state.presets_open {
                    "Close"
                } else {
                    "Choose"
                },
                true,
                State::toggle_presets,
            )),
    );
    if !state.presets_open {
        return panel;
    }
    if let Some(detail) = &state.presets_failed {
        panel = panel.child(
            label(detail.as_str(), 11.5, 500.0, ERROR)
                .key("machine-presets-failed")
                .wrap_anywhere(),
        );
    }
    let Some(presets) = state.subagent_presets.as_ref() else {
        return panel.child(label(
            if state.presets_busy {
                "Loading presets..."
            } else {
                "No presets to offer."
            },
            11.5,
            450.0,
            MUTED,
        ));
    };
    if presets.is_empty() {
        return panel.child(label(
            "No preset can be started on a machine yet.",
            11.5,
            450.0,
            MUTED,
        ));
    }
    for preset in presets {
        panel = panel.child(machine_preset_row(state, machine, preset));
    }
    panel
}

/// One preset a machine can start: what it is, where it already runs, and
/// the one thing to do about it on this machine.
fn machine_preset_row(state: &State, machine: &MachineRow, preset: &PresetChoice) -> El {
    let off = crate::app::preset_off_on(preset, &machine.id);
    let held = crate::app::preset_on_machine(preset, &machine.id);
    let pending = format!("{}@{}", preset.preset, machine.id);
    let starting = state.preset_busy.as_deref() == Some(pending.as_str());
    let busy = state.preset_busy.is_some();
    let title = if preset.name.is_empty() {
        preset.preset.clone()
    } else {
        preset.name.clone()
    };
    let mut panel = col()
        .key(format!("machine-preset-{}", preset.preset))
        .w_full()
        .padding(8.0)
        .gap(3.0)
        .radius(6.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(title.as_str(), 12.5, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(preset.kind.as_str(), 10.5, 450.0, MUTED)),
        );
    if !preset.description.is_empty() {
        panel = panel.child(label(preset.description.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
    }
    if preset.connected_here {
        panel = panel.child(label("This computer has it too.", 10.5, 450.0, MUTED));
    }
    if !preset.on_machines.is_empty() {
        let machines = preset.on_machines.join(", ");
        panel = panel.child(
            label(
                crate::i18n::fill("Connected on {machines}.", &[("machines", &machines)]).as_str(),
                10.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    let mut actions = row().w_full().gap(8.0);
    if let Some(entry) = off {
        actions = actions.child(caption_button(
            &format!("machine-preset-switch-{}", preset.preset),
            "Switch back on",
            !busy,
            {
                let name = entry.name.clone();
                move |s: &mut State| s.toggle_agent(&name, true)
            },
        ));
    } else if held {
        actions = actions.child(label("Already connected here.", 10.5, 450.0, MUTED));
    } else {
        actions = actions.child(caption_button(
            &format!("machine-preset-connect-{}", preset.preset),
            "Connect",
            !busy,
            {
                let machine = machine.id.clone();
                let preset = preset.preset.clone();
                move |s: &mut State| s.connect_preset(&machine, &preset)
            },
        ));
    }
    if starting {
        actions = actions.child(label("Connecting...", 10.5, 500.0, GOLD));
    }
    panel.child(actions)
}

/// The machine's own sheet: what it is, how it is doing, and the presses
/// that change it.
fn machine_detail_view(state: &State, machine: &MachineRow) -> El {
    let busy = state.machines_busy;
    let install_id = machine.id.clone();
    let probe_id = machine.id.clone();
    let remove_id = machine.id.clone();
    let field = |key: &'static str, title: &'static str, value: String| {
        col()
            .key(key)
            .gap(3.0)
            .child(label(title, 11.0, 500.0, MUTED))
            .child(label(value.as_str(), 12.5, 450.0, TEXT).wrap_anywhere())
    };
    let installing = machine
        .install
        .as_ref()
        .is_some_and(|install| install.running);
    let problems: Vec<String> = state
        .machine_problems
        .iter()
        .filter(|problem| problem.id == machine.id)
        .map(|problem| problem.detail.clone())
        .collect();
    let shown: Vec<String> = if state.machine_problems_asked {
        problems
    } else {
        machine.problems.clone()
    };
    let mut panel = col()
        .key("machine-detail")
        .w_full()
        .gap(10.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(machine.name.as_str(), 20.0, 650.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(machine_led(machine)),
        )
        .child(label(machine_state_line(machine).as_str(), 12.5, 500.0, MUTED).wrap_anywhere())
        .child(field("machine-detail-id", "Id", machine.id.clone()))
        .child(field(
            "machine-detail-transport",
            "Connection",
            if machine.transport == "local" {
                "This computer".into()
            } else {
                "ssh".into()
            },
        ));
    if machine.transport == "ssh" {
        panel = panel.child(field(
            "machine-detail-auth",
            "Login",
            if machine.auth.as_deref() == Some("password") {
                "Password (kept on this computer)".into()
            } else {
                "Key".into()
            },
        ));
    }
    panel = panel.child(field(
        "machine-detail-node",
        "Node",
        machine_node_line(machine),
    ));
    if machine.transport == "ssh" {
        let mut names = machine.agents_here.clone();
        for name in &machine.agents_off_here {
            names.push(crate::i18n::fill(
                "{name} (switched off)",
                &[("name", name)],
            ));
        }
        panel = panel.child(field(
            "machine-detail-agents",
            "Agents on this machine",
            if names.is_empty() {
                "None yet".into()
            } else {
                names.join("\n")
            },
        ));
    }
    if machine.transport == "ssh" {
        panel = panel.child(machine_presets_view(state, machine));
    }
    panel = panel.child(field(
        "machine-detail-paths",
        "Work directories",
        if machine.paths.is_empty() {
            "None listed".into()
        } else {
            machine.paths.join("\n")
        },
    ));
    panel = panel.child(field(
        "machine-detail-problems",
        "Doctor results",
        if shown.is_empty() {
            "Nothing to report".into()
        } else {
            shown.join("\n")
        },
    ));
    if let Some(failed) = state.machine_failed.get(machine.id.as_str()) {
        panel = panel.child(
            label(failed.as_str(), 12.0, 500.0, ERROR)
                .key("machine-detail-failed")
                .wrap_anywhere(),
        );
    }
    let mut actions = row().w_full().gap(8.0).flex_wrap();
    if machine.transport == "ssh" && !machine.node_current {
        actions = actions.child(button(
            "machine-detail-install",
            if machine.node_version.is_some() {
                "Update node"
            } else {
                "Install node"
            },
            true,
            !busy && !installing,
            move |s: &mut State| s.install_machine_node(&install_id, ""),
        ));
    }
    if machine.transport == "ssh" {
        actions = actions.child(button(
            "machine-detail-probe",
            "Test link",
            false,
            !busy,
            move |s: &mut State| s.probe_machine(&probe_id),
        ));
    }
    actions = actions
        .child(button(
            "machine-detail-doctor",
            "Check",
            false,
            !busy,
            State::run_machine_doctor,
        ))
        .child(button(
            "machine-detail-remove",
            "Remove machine",
            false,
            !busy,
            move |s: &mut State| s.remove_machine(&remove_id),
        ))
        .child(button(
            "machine-detail-close",
            "Done",
            false,
            true,
            State::close_machine,
        ));
    panel.child(actions)
}

/// The machines half of the Agent Hub: the list on the left, the machine or
/// the register form on the right.
fn machines_page(state: &State) -> El {
    let mut panel = col()
        .key("machines-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(14.0)
        .fill(color(PAGE));
    if let Some(error) = &state.machines_error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let register = button(
        "machines-register",
        "Register a machine",
        true,
        !state.machines_busy,
        State::open_machine_form,
    );
    let mut list = col()
        .w(300.0)
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(8.0)
        .child(register);
    let Some(rows) = &state.machines else {
        list = list.child(label(
            if state.machines_busy {
                "Loading machines..."
            } else {
                "No machines loaded."
            },
            13.0,
            500.0,
            MUTED,
        ));
        return panel.child(
            row()
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .gap(18.0)
                .child(page_scroll(list, "machines-list-scroll"))
                .child(el().w(1.0).h_full().fill(color(RULE)))
                .child(col().grow(1.0).center().child(label(
                    "Select a machine",
                    14.0,
                    500.0,
                    MUTED,
                ))),
        );
    };
    if rows.is_empty() {
        list = list.child(
            label(
                "No machine is registered yet. Register one, then install the node on it.",
                12.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    for machine in rows {
        list = list.child(machine_card(state, machine));
    }
    let detail = if state.machine_form.is_some() {
        machine_form_view(state)
    } else if let Some(id) = state.machine_selected.as_deref()
        && let Some(machine) = rows.iter().find(|machine| machine.id == id)
    {
        machine_detail_view(state, machine)
    } else {
        col()
            .grow(1.0)
            .center()
            .child(label("Select a machine", 14.0, 500.0, MUTED))
    };
    panel.child(
        row()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(18.0)
            .child(page_scroll(list, "machines-list-scroll"))
            .child(el().w(1.0).h_full().fill(color(RULE)))
            .child(detail),
    )
}

fn extagents_page(state: &State) -> El {
    let title = shared_word("gui.nav.hub", "Connectors");
    let agents_label = shared_word("gui.hub.agents", "Agents");
    let channels_label = shared_word("gui.hub.channels", "Channels");
    let machines_label = shared_word("gui.hub.machines", "Machines");
    let tabs = segmented_control(
        "extagents-tabs",
        vec![
            segmented_tab(
                "extagents-tab-agents",
                agents_label.as_str(),
                state.extagents_tab == ExtAgentsTab::Agents,
                None,
                |s: &mut State| s.set_extagents_tab(ExtAgentsTab::Agents),
            ),
            segmented_tab(
                "extagents-tab-channels",
                channels_label.as_str(),
                state.extagents_tab == ExtAgentsTab::Channels,
                None,
                |s: &mut State| s.set_extagents_tab(ExtAgentsTab::Channels),
            ),
            segmented_tab(
                "extagents-tab-machines",
                machines_label.as_str(),
                state.extagents_tab == ExtAgentsTab::Machines,
                None,
                |s: &mut State| s.set_extagents_tab(ExtAgentsTab::Machines),
            ),
        ],
    )
    .role("tablist");
    let refresh_enabled = match state.extagents_tab {
        ExtAgentsTab::Agents => !state.extagents_busy,
        ExtAgentsTab::Channels => !state.channels_busy,
        ExtAgentsTab::Machines => !state.machines_busy,
    };
    let refresh_action: fn(&mut State) = match state.extagents_tab {
        ExtAgentsTab::Agents => State::refresh_extagents,
        ExtAgentsTab::Channels => State::refresh_channels,
        ExtAgentsTab::Machines => State::refresh_machines,
    };
    let refresh_label = shared_word("gui.skillsTools.hub.refresh", "Refresh");
    let refresh = row()
        .key("extagents-refresh")
        .role("button")
        .label(refresh_label.as_str())
        .focusable(refresh_enabled)
        .disabled(!refresh_enabled)
        .h(28.0)
        .px(10.0)
        .center()
        .radius(8.0)
        .hover_fill(color(WASH))
        .child(label(refresh_label.as_str(), 12.5, 500.0, MUTED))
        .on_press(refresh_action);
    let mut panel = col()
        .key("extagents-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(14.0)
        .fill(color(PAGE));
    panel = panel.child(page_bar(
        title.as_str(),
        vec![tabs, refresh],
        "extagents-close",
        State::close_extagents,
    ));
    let sub = match state.extagents_tab {
        ExtAgentsTab::Agents => shared_word(
            "gui.page.agents_sub",
            "Raven coordinates the agents you connect: it delegates tasks, orchestrates the work and brings the results together.",
        ),
        ExtAgentsTab::Channels => shared_word(
            "gui.page.conn_sub",
            "Raven joins the chat apps you already use, so you can hand it work and get results back from WeChat, Feishu, Telegram and more.",
        ),
        ExtAgentsTab::Machines => shared_word(
            "gui.page.machines_sub",
            "The machines Raven can hand work to besides this computer: register one, put the node on it, then pick it when an agent is connected.",
        ),
    };
    panel = panel.child(label(sub.as_str(), 12.5, 450.0, MUTED).wrap_anywhere());
    if state.extagents_tab == ExtAgentsTab::Channels {
        return panel.child(connections_page(state));
    }
    if state.extagents_tab == ExtAgentsTab::Machines {
        return panel.child(machines_page(state));
    }
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    if state.extagents_rows.is_none() {
        return panel.child(label(
            if state.extagents_busy {
                "Loading agents..."
            } else {
                "No agents loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    }
    let entries = state.agent_entries();
    panel = panel.child(agent_filter_row(state));
    panel = panel.child(label(
        crate::i18n::fill("{count} agents", &[("count", &entries.len().to_string())]),
        12.0,
        500.0,
        MUTED,
    ));
    if entries.is_empty() {
        panel = panel.child(label("No agent answers this question.", 12.5, 450.0, MUTED));
    }
    let mut list = col()
        .w(320.0)
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(6.0);
    let mut current = String::new();
    for entry in &entries {
        let group = entry.group();
        if group != current.as_str() {
            current = group.to_owned();
            list = list.child(
                label(
                    if current.is_empty() {
                        "Agents"
                    } else {
                        current.as_str()
                    },
                    12.5,
                    600.0,
                    MUTED,
                )
                .px(4.0)
                .pt(8.0),
            );
        }
        list = list.child(match entry {
            AgentGridEntry::Row(row) => agent_row(state, row),
            AgentGridEntry::Family {
                family,
                section,
                members,
            } => agent_family_row(state, family, section, members),
        });
    }
    panel.child(
        row()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(18.0)
            .child(page_scroll(list, "extagents-list"))
            .child(el().w(1.0).h_full().fill(color(RULE)))
            .child(if state.agent_family_selected.is_some() {
                agent_family_view(state)
            } else {
                agent_detail_view(state)
            }),
    )
}

fn trajectory_entry_row(state: &State, entry: &TrajectoryEntry) -> El {
    let selected = state.trajectory_selected.as_deref() == Some(entry.entry_id.as_str());
    let id = entry.entry_id.clone();
    let revision = entry.revision;
    let ink = match entry.operation_status.as_str() {
        "ok" => GREEN,
        "error" => ERROR,
        "running" => GOLD,
        _ => MUTED,
    };
    let title = if entry.span_name.is_empty() {
        entry.kind.clone()
    } else {
        format!("{} {}", entry.kind, entry.span_name)
    };
    let turn = entry
        .turn_number
        .map(|number| number.to_string())
        .unwrap_or_else(|| "-".into());
    let mut item = row()
        .key(format!("trajectory-{}", entry.entry_id))
        .role("button")
        .label(title.as_str())
        .checked(selected)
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
        .child(el().size(6.0, 6.0).radius(3.0).fill(color(ink)))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(
                    label(
                        title.as_str(),
                        12.5,
                        550.0,
                        if selected { TEXT } else { MUTED },
                    )
                    .truncate(),
                )
                .child(
                    label(
                        format!(
                            "{} / {} / turn {}",
                            entry.operation_status, entry.origin, turn
                        ),
                        10.5,
                        450.0,
                        MUTED,
                    )
                    .truncate(),
                ),
        )
        .child(label(entry.event_time.as_str(), 10.0, 450.0, MUTED).truncate());
    item = item
        .on_press(move |s: &mut State, tx: &mut rune::Tx| s.select_trajectory(&id, revision, tx));
    item
}

/// The readable title of a block the gateway names by id, when the
/// catalogue knows it; any other id stays as the gateway wrote it.
fn trajectory_block_title(id: &str) -> &str {
    match id {
        "content" => "Content",
        "media" => "Attachments",
        "origin" => "Origin",
        "capabilities" => "Capabilities",
        "end" => "How the turn ended",
        "turn" => "Turn",
        "messages" => "Messages",
        "system" => "System prompt",
        "prompt" => "User input",
        "model" => "Model and parameters",
        "tools" => "Tool definitions",
        "request" => "Request",
        "thinking" => "Thinking",
        "reasoning" => "Reasoning",
        "thinkingBlocks" => "Thinking blocks",
        "toolCalls" => "Tool calls",
        "finish" => "Finish",
        "usage" => "Usage",
        "response" => "Response metadata",
        "tool" => "Tool",
        "params" => "Parameters",
        "schema" => "Schema",
        "result" => "Result",
        "skill" => "Skill",
        "skills" => "Skills",
        "stats" => "Statistics",
        "query" => "Query",
        "decision" => "Decision",
        "task" => "Task",
        "candidates" => "Candidates",
        "agent" => "Agent",
        "settings" => "Settings",
        "hits" => "Hits",
        "injected" => "Injected skills",
        "used" => "Used skills",
        "position" => "Position",
        "operation" => "Operation",
        "qa" => "Question and answer",
        "summary" => "Reply summary",
        "plugin" => "Plugin",
        "contribution" => "Contribution",
        "transcript" => "Transcript",
        "frames" => "Frame references",
        "replay" => "Replay",
        "attributes" => "Attributes",
        "error" => "Error",
        "timing" => "Timing",
        "relations" => "Relations",
        "integrity" => "Data integrity",
        "raw" => "Raw record",
        "outline" => "Outline",
        other => other,
    }
}

/// The sentence an availability code stands for; a code the catalogue does
/// not know stays the code itself.
fn trajectory_availability(code: &str) -> &str {
    match code {
        "empty" => "Recorded, but empty",
        "missing" => "The recorded file is missing",
        "not_recorded" => "Not recorded",
        "truncated" => "Over the read limit; only part is shown",
        "unreadable" => "The recorded file could not be read",
        "unsupported" => "Not supported for this entry",
        other => other,
    }
}

/// The sentence an integrity code stands for; a code the catalogue does not
/// know stays the code itself.
fn trajectory_integrity(code: &str) -> &str {
    match code {
        "artifact_outside_store" => "A recorded path points outside the trace store",
        "artifact_missing" => "A recorded file is missing",
        "artifact_unreadable" => "A recorded file could not be read",
        "artifact_truncated" => "A recorded file is over the read limit",
        "blob_missing" => "A message blob is missing",
        "blob_truncated" => "A message blob is over the read limit",
        other => other,
    }
}

fn trajectory_block_row(state: &State, block: &TrajectoryBlockDescriptor) -> El {
    let meta = state.trajectory_block_meta.get(&block.id);
    let renderer = meta
        .map(|meta| meta.renderer.as_str())
        .filter(|renderer| !renderer.is_empty())
        .unwrap_or(block.renderer.as_str());
    let availability = meta
        .map(|meta| meta.availability.as_str())
        .filter(|availability| !availability.is_empty())
        .unwrap_or(block.availability.as_str());
    let preview = block
        .preview
        .as_ref()
        .map(|value| value.to_string().chars().take(240).collect::<String>())
        .unwrap_or_default();
    let mut head = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .child(
            label(trajectory_block_title(&block.id), 12.0, 600.0, TEXT)
                .grow(1.0)
                .truncate(),
        )
        .child(label(renderer, 10.5, 450.0, MUTED));
    if let Some(total) = meta.and_then(|meta| meta.total_items) {
        let said = crate::i18n::fill("{n} items", &[("n", &total.to_string())]);
        head = head.child(label(said.as_str(), 10.5, 450.0, MUTED));
    }
    head = head
        .child(label(
            trajectory_availability(availability),
            10.5,
            500.0,
            if availability == "available" {
                GREEN
            } else {
                MUTED
            },
        ))
        .child(caption_button(
            &format!("trajectory-block-open-{}", block.id),
            "Open",
            !state.trajectory_block_busy && availability == "available",
            {
                let id = block.id.clone();
                move |s: &mut State| s.open_trajectory_block(&id)
            },
        ));
    let mut panel = col()
        .w_full()
        .padding(8.0)
        .gap(2.0)
        .radius(6.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(head);
    if let Some(op) = &block.related_operation {
        let said = crate::i18n::fill("From the owning call: {op}", &[("op", op)]);
        panel = panel.child(label(said.as_str(), 10.5, 450.0, MUTED).wrap_anywhere());
    }
    if let Some(meta) = meta {
        if meta.truncated || availability == "truncated" {
            panel = panel.child(label("Only part is shown", 10.5, 500.0, GOLD));
        }
        for code in &meta.integrity {
            panel =
                panel.child(label(trajectory_integrity(code), 10.5, 450.0, GOLD).wrap_anywhere());
        }
    }
    if !preview.is_empty() {
        panel = panel.child(label(preview.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
    }
    if let Some(reason) = &block.reason {
        panel = panel.child(label(reason.as_str(), 10.5, 450.0, MUTED).wrap_anywhere());
    }
    // The block read in full, under the preview it replaces.
    if let Some(body) = state.trajectory_blocks.get(&block.id) {
        let copied = state.trajectory_copied.as_deref() == Some(block.id.as_str());
        let mut area = col()
            .key(format!("trajectory-block-body-{}", block.id))
            .w_full()
            .gap(3.0)
            .padding(6.0)
            .radius(5.0)
            .fill(color(BASE))
            .child(
                row()
                    .w_full()
                    .justify_end()
                    .child(trajectory_copy_button(&block.id, renderer, copied)),
            )
            .child(trajectory_block_body(state, &block.id, renderer, body));
        if state.trajectory_block_cursors.contains_key(&block.id) {
            let id = block.id.clone();
            area = area.child(row().w_full().child(caption_button(
                &format!("trajectory-block-more-{}", block.id),
                if state.trajectory_block_busy {
                    "Loading"
                } else {
                    "Load more"
                },
                !state.trajectory_block_busy,
                move |s: &mut State| s.load_more_trajectory_block(&id),
            )));
        }
        panel = panel.child(area);
    }
    panel
}

/// What a block's Copy button puts on the clipboard: its body as text, the
/// JSON the web client copies.
fn trajectory_block_copy_text(renderer: &str, data: &Value) -> String {
    let pretty = |value: &Value| serde_json::to_string_pretty(value).unwrap_or_default();
    match renderer {
        "text" => match data {
            Value::String(text) => text.clone(),
            _ => data
                .get("text")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_owned(),
        },
        "json" => pretty(data.get("value").unwrap_or(data)),
        "key_values" | "messages" | "items" | "references" => {
            pretty(data.get("items").unwrap_or(&Value::Array(Vec::new())))
        }
        _ => pretty(data),
    }
}

/// The button that copies a block's body and turns into a tick for a moment
/// after the press. The text is built on the press, not on every rebuild, so
/// a large block costs nothing until it is copied.
fn trajectory_copy_button(block_id: &str, renderer: &str, copied: bool) -> El {
    let title = if copied { "Copied" } else { "Copy" };
    let ink = if copied { GREEN } else { MUTED };
    let id = block_id.to_owned();
    let renderer = renderer.to_owned();
    row()
        .key(format!("trajectory-block-copy-{block_id}"))
        .role("button")
        .label(crate::i18n::localize(title.into()))
        .focusable(true)
        .h(22.0)
        .px(7.0)
        .gap(5.0)
        .radius(6.0)
        .hover_fill(color(WASH))
        .child(glyph(
            if copied { &icons::TICK } else { &icons::COPY },
            12.0,
            ink,
        ))
        .child(label(title, 11.0, 550.0, ink))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
            let Some(data) = s.trajectory_blocks.get(&id) else {
                return;
            };
            let text = trajectory_block_copy_text(&renderer, data);
            let id = id.clone();
            tx.copy_then(
                text,
                move |s: &mut State, res: Result<(), rune::CopyError>, tx: &mut rune::Tx| {
                    if res.is_ok() {
                        s.trajectory_copied = Some(id.clone());
                        s.trajectory_copied_at = Some(s.clock_s);
                        tx.wake_after_key(
                            rune::WakeKey::new(1),
                            std::time::Duration::from_millis(2100),
                        );
                    }
                },
            );
        })
}

/// A block's body in the shape its renderer names: text as it was written,
/// key-values as rows, lists by their shape, and JSON as the tree it is.
fn trajectory_block_body(state: &State, block_id: &str, renderer: &str, data: &Value) -> El {
    match renderer {
        "text" => {
            let text = match data {
                Value::String(text) => Some(text.as_str()),
                _ => data.get("text").and_then(Value::as_str),
            };
            match text {
                Some(text) if !text.is_empty() => col().w_full().child(
                    label(text, 11.5, 450.0, TEXT)
                        .wrap_anywhere()
                        .selectable(true),
                ),
                _ => label("(empty string)", 11.0, 450.0, MUTED),
            }
        }
        "key_values" => {
            let Some(items) = data
                .get("items")
                .and_then(Value::as_array)
                .filter(|items| !items.is_empty())
            else {
                return label("(empty list)", 11.0, 450.0, MUTED);
            };
            let mut list = col().w_full().gap(3.0);
            for (index, item) in items.iter().enumerate() {
                list = list.child(trajectory_kv_row(state, block_id, index, item, items));
            }
            list
        }
        "messages" | "items" | "references" => {
            trajectory_list_body(state, block_id, renderer, data)
        }
        "json" => trajectory_json_tree(
            state,
            block_id,
            "trajectory-json",
            data.get("value").unwrap_or(data),
            0,
        ),
        _ => trajectory_json_tree(state, block_id, "trajectory-json", data, 0),
    }
}

/// What a gateway placeholder object says, when the value is one.
fn trajectory_placeholder(value: &Value) -> Option<String> {
    let map = value.as_object()?;
    if map.get("$oversize") == Some(&Value::Bool(true)) {
        let bytes = map
            .get("bytes")
            .and_then(Value::as_u64)
            .map(|n| n.to_string())
            .unwrap_or_else(|| "?".into());
        return Some(crate::i18n::fill(
            "Too large to show ({bytes} bytes)",
            &[("bytes", &bytes)],
        ));
    }
    if map.get("$depth_truncated") == Some(&Value::Bool(true)) {
        return Some(crate::i18n::localize("Deeper levels not shown".into()));
    }
    None
}

/// A JSON value as an indented tree whose containers fold: the initial
/// levels open on their own and any other node opens on a press.
fn trajectory_json_tree(state: &State, path: &str, key: &str, value: &Value, depth: usize) -> El {
    col().key(key).w_full().gap(1.0).child(trajectory_json_node(
        state,
        path.to_owned(),
        None,
        value,
        depth,
    ))
}

fn trajectory_json_line(said: &str, depth: usize) -> El {
    text(said)
        .font(TextStyle::new(11.0, 450.0).mono().lh(16.0))
        .color(color(TEXT))
        .ml(depth as f32 * 14.0)
        .wrap_anywhere()
        .selectable(true)
}

fn trajectory_json_node(
    state: &State,
    path: String,
    name: Option<&str>,
    value: &Value,
    depth: usize,
) -> El {
    if let Some(said) = trajectory_placeholder(value) {
        let said = match name {
            Some(name) => format!("{name}: {said}"),
            None => said,
        };
        return trajectory_json_line(said.as_str(), depth);
    }
    let children: Option<Vec<(String, String, &Value)>> = match value {
        Value::Object(map) => Some(
            map.iter()
                .filter(|(key, _)| key.as_str() != "$more_keys")
                .enumerate()
                .map(|(index, (key, child))| (index.to_string(), key.clone(), child))
                .collect(),
        ),
        Value::Array(items) => Some(
            items
                .iter()
                .enumerate()
                .map(|(index, child)| (index.to_string(), format!("[{index}]"), child))
                .collect(),
        ),
        _ => None,
    };
    let Some(children) = children else {
        let said = match name {
            Some(name) => format!("{name}: {}", json_value(value)),
            None => json_value(value),
        };
        return trajectory_json_line(said.as_str(), depth);
    };
    let count = children.len();
    let shown = state
        .trajectory_json_shown
        .get(&path)
        .copied()
        .unwrap_or(TRAJECTORY_CHILD_CHUNK)
        .min(count);
    let open = state
        .trajectory_json_folds
        .get(&path)
        .copied()
        .unwrap_or(depth < TRAJECTORY_JSON_OPEN_DEPTH);
    let shape = match value {
        Value::Array(_) => format!("[{count}]"),
        _ => format!("{{{count}}}"),
    };
    let header_text = match name {
        Some(name) => format!("{name}: {shape}"),
        None => shape,
    };
    let caret = if open { "\u{25be}" } else { "\u{25b8}" };
    let toggle_path = path.clone();
    let header = row()
        .key(format!("trajectory-json-fold-{path}"))
        .role("button")
        .label(header_text.as_str())
        .focusable(true)
        .items_start()
        .gap(4.0)
        .w_full()
        .ml(depth as f32 * 14.0)
        .on_press(move |s: &mut State| s.set_trajectory_json_fold(&toggle_path, !open))
        .child(label(format!("{caret} {header_text}"), 11.0, 450.0, TEXT).wrap_anywhere());
    let mut outer = col().w_full().gap(1.0).child(header);
    if open {
        let mut kids = col().w_full().gap(1.0);
        for (child_key, display_name, child) in children.iter().take(shown) {
            let child_path = format!("{path}/{child_key}");
            kids = kids.child(trajectory_json_node(
                state,
                child_path,
                Some(display_name.as_str()),
                child,
                depth + 1,
            ));
        }
        if let Some(map) = value.as_object()
            && let Some(more) = map
                .get("$more_keys")
                .and_then(Value::as_u64)
                .filter(|n| *n > 0)
        {
            let said = crate::i18n::fill("{n} more keys", &[("n", &more.to_string())]);
            kids =
                kids.child(label(said.as_str(), 10.5, 450.0, MUTED).ml((depth + 1) as f32 * 14.0));
        }
        if count > shown {
            let rest = count - shown;
            let n = TRAJECTORY_CHILD_CHUNK.min(rest);
            let title = crate::i18n::fill(
                "Show {n} more of {rest}",
                &[("n", &n.to_string()), ("rest", &rest.to_string())],
            );
            let more_path = path.clone();
            kids = kids.child(
                caption_button(
                    &format!("trajectory-json-more-{path}"),
                    title.as_str(),
                    true,
                    move |s: &mut State| {
                        s.show_more_trajectory_json(&more_path, shown + TRAJECTORY_CHILD_CHUNK)
                    },
                )
                .ml((depth + 1) as f32 * 14.0),
            );
        }
        outer = outer.child(kids);
    }
    outer
}

fn trajectory_kv_string(rows: &[Value], key: &str) -> Option<String> {
    rows.iter()
        .filter_map(Value::as_object)
        .find(|map| map.get("key").and_then(Value::as_str) == Some(key))
        .and_then(|map| map.get("value"))
        .and_then(Value::as_str)
        .map(str::to_owned)
}

fn trajectory_entry_by_id<'a>(state: &'a State, id: &str) -> Option<&'a TrajectoryEntry> {
    state
        .trajectory_entries
        .as_ref()?
        .iter()
        .find(|entry| entry.entry_id == id)
}

fn trajectory_entry_by_span<'a>(
    state: &'a State,
    trace: &str,
    span: &str,
) -> Option<&'a TrajectoryEntry> {
    if trace.is_empty() || span.is_empty() {
        return None;
    }
    state
        .trajectory_entries
        .as_ref()?
        .iter()
        .find(|entry| entry.trace_id == trace && entry.span_id == span)
}

/// A relation value as a link to the row it names, when the list holds that
/// row; a target the list does not hold stays plain text.
fn trajectory_relation_link(key: String, target: Option<&TrajectoryEntry>, text: String) -> El {
    match target {
        Some(entry) => {
            let id = entry.entry_id.clone();
            let revision = entry.revision;
            row()
                .key(key)
                .role("button")
                .label(text.as_str())
                .focusable(true)
                .h(20.0)
                .px(6.0)
                .center()
                .radius(5.0)
                .hover_fill(color(WASH))
                .child(label(text, 10.5, 600.0, MUTED))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.select_trajectory(&id, revision, tx)
                })
        }
        None => label(text.as_str(), 11.5, 450.0, MUTED),
    }
}

/// One row of a key-values block: the key, what it holds, and where the
/// value came from when the gateway said.
fn trajectory_kv_row(
    state: &State,
    block_id: &str,
    index: usize,
    item: &Value,
    items: &[Value],
) -> El {
    let Some(map) = item.as_object() else {
        return trajectory_json_tree(
            state,
            &format!("{block_id}:kv:{index}"),
            &format!("trajectory-kv-{index}"),
            item,
            0,
        );
    };
    let key = map.get("key").and_then(Value::as_str).unwrap_or_default();
    if key == "$omitted" {
        let n = map.get("value").and_then(Value::as_u64).unwrap_or(0);
        let said = crate::i18n::fill("{n} more not shown", &[("n", &n.to_string())]);
        return label(said.as_str(), 10.5, 450.0, MUTED);
    }
    let value = map.get("value").unwrap_or(&Value::Null);
    let source = match map.get("source").and_then(Value::as_str) {
        Some("derived") => Some("Derived"),
        Some("attribute") => Some("Attribute"),
        Some("artifact") => Some("Artifact"),
        _ => None,
    };
    let mut line = row()
        .key(format!("trajectory-kv-{index}"))
        .w_full()
        .items_start()
        .gap(8.0)
        .child(label(key, 11.0, 600.0, MUTED).w(140.0).truncate());
    let relation = block_id == "relations";
    if relation
        && key == "sibling_entries"
        && let Some(array) = value.as_array()
    {
        let mut links = col().gap(2.0).grow(1.0);
        for (at, entry_value) in array.iter().enumerate() {
            let cell = match entry_value.as_str() {
                Some(id) => trajectory_relation_link(
                    format!("trajectory-rel-{index}-{at}"),
                    trajectory_entry_by_id(state, id),
                    id.to_owned(),
                ),
                None => label(json_value(entry_value).as_str(), 11.5, 450.0, TEXT),
            };
            links = links.child(cell);
        }
        line = line.child(links);
    } else if relation
        && (key == "turn_span_id" || key == "parent_span_id")
        && let Some(span) = value.as_str()
    {
        let trace = trajectory_kv_string(items, "trace_id").unwrap_or_default();
        let target = trajectory_entry_by_span(state, &trace, span);
        line = line.child(trajectory_relation_link(
            format!("trajectory-rel-{index}"),
            target,
            span.to_owned(),
        ));
    } else if relation
        && key == "trace.dispatched_by_span_id"
        && let Some(span) = value.as_str()
    {
        let trace = trajectory_kv_string(items, "trace.dispatched_in_trace_id").unwrap_or_default();
        let target = trajectory_entry_by_span(state, &trace, span);
        line = line.child(trajectory_relation_link(
            format!("trajectory-rel-{index}"),
            target,
            span.to_owned(),
        ));
    } else {
        line = match value {
            Value::Null => line.child(label("null", 11.0, 450.0, MUTED)),
            Value::String(text) if text.is_empty() => {
                line.child(label("(empty string)", 11.0, 450.0, MUTED))
            }
            Value::String(text) => line.child(
                label(text.as_str(), 11.5, 450.0, TEXT)
                    .wrap_anywhere()
                    .grow(1.0),
            ),
            Value::Bool(flag) => line.child(label(flag.to_string().as_str(), 11.5, 450.0, TEXT)),
            Value::Number(number) => {
                line.child(mono_label(number.to_string().as_str(), 11.5, 450.0, TEXT))
            }
            Value::Array(_) | Value::Object(_) => line.child(
                trajectory_json_tree(
                    state,
                    &format!("{block_id}:kv:{index}"),
                    &format!("trajectory-kv-{index}-value"),
                    value,
                    0,
                )
                .grow(1.0),
            ),
        };
    }
    if let Some(source) = source {
        line = line.child(label(source, 10.5, 500.0, MUTED));
    }
    line
}

/// A list-shaped block: messages with their metadata and content, items
/// with their head and JSON, references with their key, target and kind.
/// A long list draws the first chunk and offers the rest on a press.
fn trajectory_list_body(state: &State, block_id: &str, renderer: &str, data: &Value) -> El {
    let Some(items) = data
        .get("items")
        .and_then(Value::as_array)
        .filter(|items| !items.is_empty())
    else {
        return label("(empty list)", 11.0, 450.0, MUTED);
    };
    let path = format!("list:{block_id}:{renderer}");
    let shown = state
        .trajectory_json_shown
        .get(&path)
        .copied()
        .unwrap_or(TRAJECTORY_CHILD_CHUNK)
        .min(items.len());
    let mut list = col().w_full().gap(4.0);
    for (index, item) in items.iter().take(shown).enumerate() {
        list = list.child(match renderer {
            "messages" => trajectory_message(state, block_id, index, item),
            "references" => trajectory_reference_row(state, block_id, index, item),
            _ => trajectory_item(state, block_id, index, item),
        });
    }
    if items.len() > shown {
        let rest = items.len() - shown;
        let n = TRAJECTORY_CHILD_CHUNK.min(rest);
        let title = crate::i18n::fill(
            "Show {n} more of {rest}",
            &[("n", &n.to_string()), ("rest", &rest.to_string())],
        );
        let next = shown + TRAJECTORY_CHILD_CHUNK;
        let more_path = path.clone();
        list = list.child(caption_button(
            &format!("trajectory-list-more-{block_id}"),
            title.as_str(),
            true,
            move |s: &mut State| s.show_more_trajectory_json(&more_path, next),
        ));
    }
    list
}

fn trajectory_reference_row(state: &State, block_id: &str, index: usize, item: &Value) -> El {
    let Some(map) = item.as_object() else {
        return trajectory_json_tree(
            state,
            &format!("{block_id}:ref:{index}"),
            &format!("trajectory-ref-{index}"),
            item,
            0,
        );
    };
    let key = map.get("key").and_then(Value::as_str).unwrap_or_default();
    let reference = match map.get("ref") {
        Some(Value::String(text)) => text.clone(),
        Some(Value::Number(number)) => number.to_string(),
        _ => String::new(),
    };
    let kind = map.get("kind").and_then(Value::as_str).unwrap_or_default();
    row()
        .key(format!("trajectory-ref-{index}"))
        .w_full()
        .items_start()
        .gap(8.0)
        .child(label(key, 11.0, 600.0, MUTED))
        .child(label(reference.as_str(), 11.5, 450.0, TEXT))
        .child(label(kind, 10.5, 450.0, MUTED))
}

fn trajectory_item(state: &State, block_id: &str, index: usize, item: &Value) -> El {
    let head = item.as_object().and_then(|map| {
        ["name", "title", "id", "key"]
            .iter()
            .find_map(|key| map.get(*key).and_then(Value::as_str))
    });
    let mut entry = col()
        .key(format!("trajectory-item-{index}"))
        .w_full()
        .gap(2.0);
    if let Some(head) = head {
        entry = entry.child(label(head, 11.5, 600.0, TEXT).wrap_anywhere());
    }
    entry.child(trajectory_json_tree(
        state,
        &format!("{block_id}:item:{index}"),
        &format!("trajectory-item-{index}-json"),
        item,
        0,
    ))
}

fn trajectory_message(state: &State, block_id: &str, index: usize, item: &Value) -> El {
    let Some(map) = item.as_object() else {
        return trajectory_json_tree(
            state,
            &format!("{block_id}:msg:{index}"),
            &format!("trajectory-msg-{index}"),
            item,
            0,
        );
    };
    let meta: Vec<String> = ["role", "name", "tool_call_id", "id"]
        .iter()
        .filter_map(|key| {
            map.get(*key)
                .and_then(Value::as_str)
                .map(|value| format!("{key}: {value}"))
        })
        .collect();
    let mut entry = col()
        .key(format!("trajectory-msg-{index}"))
        .w_full()
        .gap(2.0);
    if !meta.is_empty() {
        entry =
            entry.child(label(meta.join(" \u{b7} ").as_str(), 10.5, 600.0, MUTED).wrap_anywhere());
    }
    match map.get("content") {
        Some(Value::String(text)) if !text.is_empty() => {
            entry = entry.child(
                label(text.as_str(), 11.5, 450.0, TEXT)
                    .wrap_anywhere()
                    .selectable(true),
            );
        }
        Some(Value::String(_)) | None => {}
        Some(content) => {
            entry = entry.child(trajectory_json_tree(
                state,
                &format!("{block_id}:msg:{index}:content"),
                &format!("trajectory-msg-{index}-content"),
                content,
                0,
            ));
        }
    }
    let rest: Map<String, Value> = map
        .iter()
        .filter(|(key, _)| {
            !matches!(
                key.as_str(),
                "role" | "name" | "tool_call_id" | "id" | "content"
            )
        })
        .map(|(key, value)| (key.clone(), value.clone()))
        .collect();
    if !rest.is_empty() {
        entry = entry.child(trajectory_json_tree(
            state,
            &format!("{block_id}:msg:{index}:rest"),
            &format!("trajectory-msg-{index}-rest"),
            &Value::Object(rest),
            0,
        ));
    }
    entry
}

/// The line over the trajectory page: what the index wants said, and why a
/// read it failed (the web client's status line).
fn trajectory_status_line(state: &State) -> Option<El> {
    let mut line = row()
        .key("trajectory-status")
        .role("status")
        .w_full()
        .gap(12.0)
        .items_start();
    let mut said = 0usize;
    if let Some(index) = &state.trajectory_index_state {
        let has_entries = state
            .trajectory_entries
            .as_ref()
            .is_some_and(|entries| !entries.is_empty());
        if index.phase != "ready" && has_entries {
            let done = format!("{:.1}", index.scanned_bytes as f64 / (1024.0 * 1024.0));
            let total = format!("{:.1}", index.total_bytes as f64 / (1024.0 * 1024.0));
            let text = crate::i18n::fill(
                "Scanning {done} / {total} MiB",
                &[("done", &done), ("total", &total)],
            );
            line = line.child(
                label(text.as_str(), 11.0, 450.0, MUTED)
                    .key("trajectory-status-scan")
                    .wrap_anywhere(),
            );
            said += 1;
        }
        if index.head_truncated > 0 {
            let text = crate::i18n::fill(
                "{n} earliest entries not shown",
                &[("n", &index.head_truncated.to_string())],
            );
            line = line.child(
                label(text.as_str(), 11.0, 450.0, MUTED)
                    .key("trajectory-status-head")
                    .wrap_anywhere(),
            );
            said += 1;
        }
        if let Some(failure) = &index.failure {
            let text = crate::i18n::fill("Index failed: {detail}", &[("detail", failure)]);
            line = line.child(
                label(text.as_str(), 11.0, 500.0, ERROR)
                    .key("trajectory-status-index")
                    .wrap_anywhere(),
            );
            said += 1;
        }
    }
    if let Some(fault) = &state.trajectory_fault {
        let text = crate::i18n::fill("Live update failed: {detail}", &[("detail", fault)]);
        line = line.child(
            label(text.as_str(), 11.0, 500.0, ERROR)
                .key("trajectory-status-fault")
                .wrap_anywhere(),
        );
        said += 1;
    }
    if let Some(trajectory) = &state.trajectory_state
        && !trajectory.recording_enabled
    {
        line = line.child(
            label("Tracing is off; the list will not grow", 11.0, 450.0, MUTED)
                .key("trajectory-status-recording")
                .wrap_anywhere(),
        );
        said += 1;
    }
    (said > 0).then_some(line)
}

/// The fallback when the trajectory view could not be drawn at all: the
/// failure and the way to read it again.
fn trajectory_crash_panel(fault: &str) -> El {
    let said = crate::i18n::fill(
        "The trace could not be drawn: {detail}",
        &[("detail", fault)],
    );
    col()
        .key("trajectory-crash")
        .role("alert")
        .label(said.as_str())
        .w_full()
        .gap(8.0)
        .padding(12.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(ERROR))
        .child(label(said.as_str(), 12.5, 500.0, ERROR).wrap_anywhere())
        .child(row().child(caption_button(
            "trajectory-crash-retry",
            "Try again",
            true,
            State::refresh_trajectory,
        )))
}

fn trajectory_tabs(state: &State, detail: &crate::protocol::TrajectoryDetail) -> El {
    let tabs = std::sync::Arc::new(crate::app::trajectory_visible_tabs(detail));
    let current = state.trajectory_tab();
    let at = tabs.iter().position(|id| id == current).unwrap_or(0);
    let keys = tabs.clone();
    let values = tabs.clone();
    let strip = row()
        .key("trajectory-tabs")
        .role("tablist")
        .grow(1.0)
        .min_w(0.0)
        .h(36.0)
        .scroll_x()
        .child(
            row()
                .key("trajectory-tab-items")
                .h_full()
                .center_y()
                .gap(3.0)
                .virtual_cols(
                    tabs.len(),
                    92.0,
                    move |_: &State, i| Cow::Owned(format!("trajectory-tab-{}", keys[i])),
                    move |s: &State, i| {
                        let id = values[i].clone();
                        let selected = s.trajectory_tab() == id;
                        let pinned = s.trajectory_pinned_tab() == Some(&id);
                        let title = crate::i18n::localize(
                            if id == "overview" {
                                "Overview"
                            } else {
                                trajectory_block_title(&id)
                            }
                            .to_owned(),
                        );
                        let muted = s.trajectory_detail.as_ref().is_some_and(|d| {
                            d.blocks
                                .iter()
                                .any(|block| block.id == id && block.availability != "available")
                        });
                        let mut tab = row()
                            .key(format!("trajectory-tab-{id}"))
                            .role("tab")
                            .label(title.as_str())
                            .focusable(true)
                            .checked(selected)
                            .px(9.0)
                            .h(28.0)
                            .gap(4.0)
                            .center()
                            .radius(6.0)
                            .fill(if selected {
                                color(SELECTED)
                            } else {
                                Color::TRANSPARENT
                            })
                            .hover_fill(color(PANEL))
                            .child(label(
                                title,
                                11.5,
                                600.0,
                                if selected { GOLD } else { MUTED },
                            ));
                        if muted {
                            tab = tab.child(el().size(4.0, 4.0).radius(2.0).fill(color(FAINT)));
                        }
                        if pinned {
                            tab = tab.child(
                                glyph(&icons::PIN, 11.0, GOLD)
                                    .key("trajectory-pinned")
                                    .label(crate::i18n::localize("Pinned tab".into())),
                            );
                        }
                        tab.on_press(move |s: &mut State, tx: &mut rune::Tx| {
                            s.set_trajectory_tab(&id, tx)
                        })
                    },
                )
                .virtual_rows_version((
                    light_mode(),
                    state.trajectory_detail_version,
                    detail.entry_id.clone(),
                    detail.entry_revision,
                    state.trajectory_pinned_tab().map(str::to_owned),
                )),
        );
    let arrow = |key: &str, caption: &str, name: &str, target: Option<&String>| {
        let control = row()
            .key(key)
            .role("button")
            .label(crate::i18n::localize(name.into()))
            .focusable(target.is_some())
            .disabled(target.is_none())
            .size(20.0, 28.0)
            .center()
            .radius(5.0)
            .hover_fill(color(WASH))
            .child(label(
                caption,
                14.0,
                500.0,
                if target.is_some() { MUTED } else { FAINT },
            ));
        if let Some(id) = target.cloned() {
            control.on_press(move |s: &mut State, tx: &mut rune::Tx| s.set_trajectory_tab(&id, tx))
        } else {
            control
        }
    };
    let pinned = state.trajectory_pinned_tab() == Some(current);
    row()
        .w_full()
        .center_y()
        .gap(3.0)
        .child(arrow(
            "trajectory-tab-prev",
            "<",
            "Previous tab",
            at.checked_sub(1).and_then(|i| tabs.get(i)),
        ))
        .child(strip)
        .child(arrow(
            "trajectory-tab-next",
            ">",
            "Next tab",
            tabs.get(at + 1),
        ))
        .child(
            icon_button(
                "trajectory-pin",
                &icons::PIN,
                if pinned {
                    "Unpin this tab"
                } else {
                    "Pin this tab"
                },
                pinned,
                true,
                State::toggle_trajectory_pin,
            )
            .checked(pinned),
        )
}

fn trajectory_page(state: &State, width: f32) -> El {
    let compact = width <= SPLIT_COMPACT;
    let padding = if compact { 14.0 } else { 28.0 };
    let left = ((width - 2.0 * padding - 19.0) * 0.5).max(276.0);
    let mut panel = col()
        .key("trajectory-page")
        .w_full()
        .h_full()
        .padding(padding)
        .gap(if compact { 7.0 } else { 12.0 })
        .fill(color(PAGE));
    panel = panel.child(
        row()
            .w_full()
            .min_h(33.0)
            .center_y()
            .justify_between()
            .child(label(
                shared_word("gui.trajectory.show", "Trajectory").as_str(),
                FS_PAGE,
                600.0,
                TEXT,
            ))
            .child(
                row()
                    .gap(8.0)
                    .center_y()
                    .child(view_switch(false))
                    .child(
                        button_tx(
                            "trajectory-list-view",
                            "List",
                            state.trajectory_view == TrajectoryView::List,
                            true,
                            |s, tx| s.set_trajectory_view(TrajectoryView::List, tx),
                        )
                        .checked(state.trajectory_view == TrajectoryView::List),
                    )
                    .child(
                        button_tx(
                            "trajectory-waterfall-view",
                            "Waterfall",
                            state.trajectory_view == TrajectoryView::Waterfall,
                            true,
                            |s, tx| s.set_trajectory_view(TrajectoryView::Waterfall, tx),
                        )
                        .checked(state.trajectory_view == TrajectoryView::Waterfall),
                    )
                    .child(button(
                        "trajectory-refresh",
                        "Refresh",
                        false,
                        !state.trajectory_busy,
                        State::refresh_trajectory,
                    ))
                    .child(icon_button(
                        "trajectory-close",
                        &icons::CLOSE,
                        "Close",
                        false,
                        true,
                        State::close_trajectory,
                    )),
            ),
    );
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    if state.selected.is_none() {
        return panel.child(label(
            "Open a session to see its trajectory.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    if let Some(trajectory) = &state.trajectory_state {
        panel = panel.child(label(
            format!(
                "View {} / recording {} / index {}",
                if trajectory.enabled {
                    "enabled"
                } else {
                    "disabled"
                },
                if trajectory.recording_enabled {
                    "on"
                } else {
                    "off"
                },
                state
                    .trajectory_index_state
                    .as_ref()
                    .map(|index| index.phase.as_str())
                    .filter(|phase| !phase.is_empty())
                    .unwrap_or(if state.trajectory_phase.is_empty() {
                        "-"
                    } else {
                        state.trajectory_phase.as_str()
                    })
            ),
            12.0,
            450.0,
            MUTED,
        ));
    }
    if let Some(status) = trajectory_status_line(state) {
        panel = panel.child(status);
    }
    let Some(entries) = &state.trajectory_entries else {
        if let Some(fault) = &state.trajectory_fault {
            return panel.child(trajectory_crash_panel(fault));
        }
        return panel.child(label(
            if state.trajectory_busy {
                "Loading trajectory..."
            } else {
                "No trajectory loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    panel = panel.child(label(
        crate::i18n::fill("{count} entries", &[("count", &entries.len().to_string())]),
        12.0,
        500.0,
        MUTED,
    ));
    let mut list = if state.trajectory_view == TrajectoryView::Waterfall && !entries.is_empty() {
        waterfall::waterfall(state, left)
    } else {
        let mut list = col()
            .key("trajectory-entries")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .scroll(ScrollSpec::default())
            .gap(3.0);
        if entries.is_empty() {
            list = list.child(label("No trajectory entries.", 12.0, 450.0, MUTED));
        } else {
            let count = entries.len();
            let version = state.trajectory_entries_version;
            list = list.child(
                col()
                    .key("trajectory-entry-rows")
                    .w_full()
                    .gap(3.0)
                    .growth(GrowthSpec::default())
                    .virtual_rows(
                        count,
                        49.0,
                        |s: &State, i| {
                            s.trajectory_entries
                                .as_ref()
                                .and_then(|rows| rows.get(i))
                                .map(|entry| Cow::Owned(format!("trajectory-{}", entry.entry_id)))
                                .unwrap_or_else(|| Cow::Owned(format!("trajectory-row-{i}")))
                        },
                        |s: &State, i| {
                            s.trajectory_entries
                                .as_ref()
                                .and_then(|rows| rows.get(i))
                                .map(|entry| trajectory_entry_row(s, entry))
                                .unwrap_or_else(|| el())
                        },
                    )
                    .virtual_rows_version((version, light_mode())),
            );
        }
        col()
            .key("trajectory-list-pane")
            .w(left.min(440.0))
            .h_full()
            .min_h(0.0)
            .gap(5.0)
            .child(list)
    };
    if state.trajectory_next_cursor.is_some() {
        list = list.child(row().w_full().justify_center().child(caption_button(
            "trajectory-load-more",
            if state.trajectory_more_busy {
                "Loading"
            } else {
                "Load more"
            },
            !state.trajectory_more_busy && !state.trajectory_busy,
            State::load_more_trajectory,
        )));
    }
    let detail = match &state.trajectory_detail {
        Some(detail) => {
            let title = if detail.span_name.is_empty() {
                detail.kind.clone()
            } else {
                format!("{} {}", detail.kind, detail.span_name)
            };
            let mut detail_view = col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .gap(6.0)
                .child(label(title.as_str(), 15.0, 620.0, TEXT).wrap_anywhere())
                .child(label(
                    format!(
                        "slot {} / {} / revision {}",
                        detail.slot, detail.operation_status, detail.entry_revision
                    ),
                    11.0,
                    450.0,
                    MUTED,
                ));
            if detail.failure_entry {
                detail_view = detail_view.child(label("Failure entry", 11.0, 600.0, ERROR));
            }
            for note in &detail.notes {
                detail_view =
                    detail_view.child(label(note.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
            }
            for issue in &detail.integrity {
                detail_view =
                    detail_view.child(label(issue.as_str(), 11.0, 450.0, GOLD).wrap_anywhere());
            }
            if detail.truncated {
                detail_view = detail_view.child(label("Detail truncated.", 11.0, 450.0, MUTED));
            }
            detail_view = detail_view.child(trajectory_tabs(state, detail));
            let mut blocks = col()
                .key("trajectory-blocks")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .gap(5.0);
            if let Some(block) = detail
                .blocks
                .iter()
                .find(|block| block.id == state.trajectory_tab())
            {
                blocks = blocks.child(trajectory_block_row(state, block));
            } else if detail.blocks.is_empty() {
                blocks = blocks.child(label("No blocks.", 12.0, 450.0, MUTED));
            } else {
                let count = detail.blocks.len();
                let version = (
                    detail.entry_id.clone(),
                    detail.entry_revision,
                    state.trajectory_detail_version,
                );
                blocks = blocks.child(
                    col()
                        .key("trajectory-block-rows")
                        .w_full()
                        .gap(5.0)
                        .growth(GrowthSpec::default())
                        .virtual_rows(
                            count,
                            120.0,
                            |s: &State, i| {
                                s.trajectory_detail
                                    .as_ref()
                                    .and_then(|detail| detail.blocks.get(i))
                                    .map(|block| {
                                        Cow::Owned(format!("trajectory-block-{}", block.id))
                                    })
                                    .unwrap_or_else(|| {
                                        Cow::Owned(format!("trajectory-block-row-{i}"))
                                    })
                            },
                            |s: &State, i| {
                                s.trajectory_detail
                                    .as_ref()
                                    .and_then(|detail| detail.blocks.get(i))
                                    .map(|block| trajectory_block_row(s, block))
                                    .unwrap_or_else(|| el())
                            },
                        )
                        .virtual_rows_version((version, light_mode())),
                );
            }
            detail_view = detail_view.child(blocks);
            if let Some(status) = &state.trajectory_status {
                detail_view = detail_view.child(label(status.as_str(), 11.0, 450.0, MUTED));
            }
            detail_view
        }
        None => {
            let mut empty = col().grow(1.0).center().gap(6.0).child(label(
                if state.trajectory_detail_busy {
                    "Loading entry..."
                } else {
                    "Select an entry"
                },
                13.0,
                500.0,
                MUTED,
            ));
            if let Some(status) = &state.trajectory_status {
                empty = empty.child(label(status.as_str(), 11.0, 450.0, ERROR).wrap_anywhere());
            }
            empty
        }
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

#[cfg(test)]
mod composer_tests {
    use super::{Moment, composer_slash_rows, date_line, orbs_that_fit};

    fn moment(year: i32, month: u32, day: u32, hour: u32, minute: u32) -> Moment {
        Moment {
            year,
            month,
            day,
            hour,
            minute,
        }
    }

    #[test]
    fn slash_palette_matches_command_prefixes() {
        assert_eq!(composer_slash_rows("/").len(), 2);
        assert_eq!(composer_slash_rows("/c").len(), 2);
        assert_eq!(composer_slash_rows("/co").len(), 1);
        assert_eq!(composer_slash_rows("/compress")[0].0, "/compress");
        assert!(composer_slash_rows("/compress focus").is_empty());
        assert!(composer_slash_rows("hello /clear").is_empty());
        assert!(composer_slash_rows("/zzz").is_empty());
    }

    #[test]
    fn a_question_close_to_the_last_one_gets_no_date_line() {
        let now = moment(2026, 10, 30, 18, 0);
        let earlier = moment(2026, 10, 30, 17, 40);
        assert!(date_line(Some(earlier), Some(&moment(2026, 10, 30, 17, 35)), &now).is_none());
        assert!(date_line(Some(earlier), None, &now).is_none());
        assert!(date_line(None, Some(&moment(2026, 10, 30, 9, 0)), &now).is_none());
    }

    #[test]
    fn a_question_after_a_long_gap_says_when_the_reader_came_back() {
        let now = moment(2026, 10, 30, 18, 0);
        let earlier = moment(2026, 10, 30, 17, 40);
        assert_eq!(
            date_line(Some(earlier), Some(&moment(2026, 10, 30, 9, 0)), &now),
            Some("Today 17:40".to_owned())
        );
        assert_eq!(
            date_line(
                Some(moment(2026, 10, 29, 17, 40)),
                Some(&moment(2026, 10, 28, 9, 0)),
                &now
            ),
            Some("Yesterday 17:40".to_owned())
        );
        assert_eq!(
            date_line(
                Some(moment(2026, 10, 20, 17, 40)),
                Some(&moment(2026, 10, 19, 9, 0)),
                &now
            ),
            Some("10-20 17:40".to_owned())
        );
        assert_eq!(
            date_line(
                Some(moment(2025, 10, 20, 17, 40)),
                Some(&moment(2025, 10, 19, 9, 0)),
                &now
            ),
            Some("2025-10-20 17:40".to_owned())
        );
    }

    #[test]
    fn orb_fit_matches_the_web_stack_geometry() {
        assert_eq!(orbs_that_fit(7, 200.0), 7);
        assert_eq!(orbs_that_fit(5, 114.0), 5);
        assert_eq!(orbs_that_fit(5, 113.0), 3);
        assert_eq!(orbs_that_fit(7, 120.0), 3);
        assert_eq!(orbs_that_fit(4, 10.0), 1);
        assert_eq!(orbs_that_fit(0, 100.0), 0);
    }
}

/// The sign-in panel for an entrance that signs in with a code: the code
/// itself, the three steps that lead to it, and the way back.
fn channel_qr_panel(state: &State, channel: &ChannelRow) -> El {
    let name = channel.name.clone();
    let up = channel.running == Some(true);
    let paired = channel.connected == Some(true);
    let code = state
        .channel_qr
        .as_ref()
        .filter(|qr| qr.name == name)
        .cloned();
    let phase = code
        .as_ref()
        .map(|qr| qr.phase)
        .unwrap_or(ChannelQrPhase::Waiting);
    let image = code.as_ref().and_then(|qr| qr.image.as_ref());
    let mut panel = col()
        .key("channel-qr-panel")
        .w_full()
        .gap(12.0)
        .padding(14.0)
        .radius(10.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(GOLD));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .child(label(
                crate::i18n::fill("Sign in with {name}", &[("name", &channel_label(&name))]),
                14.0,
                600.0,
                TEXT,
            ))
            .child(button(
                "channel-qr-close",
                "Close",
                false,
                true,
                State::close_channel_qr,
            )),
    );
    panel = panel.child(channel_qr_code(state, phase, image));
    let stalled = !up && (channel.enabled || !state.channels_gateway);
    let mut steps = col().w_full().gap(9.0);
    steps = steps.child(channel_qr_step(
        "1",
        channel.enabled,
        !channel.enabled,
        if channel.enabled {
            "Started"
        } else {
            "Press Connect"
        },
        None,
    ));
    steps = steps.child(channel_qr_step(
        "2",
        paired,
        up && !paired,
        if paired {
            "Scanned"
        } else {
            "Scan with your phone"
        },
        if !up && stalled {
            Some(if state.channels_gateway {
                "The code expired. Try again for a new one."
            } else {
                "Raven isn't running in the background. The code appears once it is."
            })
        } else {
            None
        },
    ));
    steps = steps.child(channel_qr_step("3", false, paired, "Start receiving", None));
    panel = panel.child(steps);
    panel = panel.child(channel_qr_footer(state, channel, up, paired));
    panel
}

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
                panel = panel.child(el().w(180.0).h(180.0).pixels_fit(pixels, SurfaceFit::Fit));
            }
            panel = panel.child(label("Scan with the app on your phone", 12.0, 500.0, MUTED));
        }
        ChannelQrPhase::Done => {
            panel = panel.child(label("Signed in", 13.0, 600.0, GREEN));
        }
        ChannelQrPhase::NoCode => {
            panel = panel.child(label(
                "Couldn't draw the code. Reinstalling Raven fixes this.",
                12.0,
                500.0,
                MUTED,
            ));
        }
        ChannelQrPhase::Down => {
            panel = panel.child(label(
                if state.channels_gateway {
                    "The code expired. Try again for a new one."
                } else {
                    "Raven isn't running in the background. The code appears once it is."
                },
                12.0,
                500.0,
                MUTED,
            ));
        }
        ChannelQrPhase::Waiting => {
            panel = panel.child(label("Getting a code...", 12.0, 500.0, MUTED));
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

/// The way out of the panel, and the one verb the step list does not carry.
fn channel_qr_footer(state: &State, channel: &ChannelRow, up: bool, paired: bool) -> El {
    let name = channel.name.clone();
    let start_name = name.clone();
    let close_name = name.clone();
    let mut foot = row().w_full().gap(10.0).center_y();
    if channel.enabled && !paired {
        foot = foot.child(button(
            &format!("channel-qr-disconnect-{name}"),
            "Disconnect",
            false,
            !state.channels_busy,
            move |s: &mut State| s.toggle_channel(&close_name),
        ));
    } else {
        foot = foot.child(el().w(90.0));
    }
    foot = foot.child(label(
        if up && !paired {
            "Waiting for the scan. Closing this won't stop it."
        } else {
            ""
        },
        11.5,
        450.0,
        MUTED,
    ));
    if !channel.enabled {
        foot = foot.child(button(
            &format!("channel-qr-connect-{name}"),
            "Connect",
            true,
            !state.channels_busy,
            move |s: &mut State| s.start_channel(&start_name),
        ));
    } else if paired {
        foot = foot.child(button(
            "channel-qr-done",
            "Done",
            true,
            true,
            State::close_channel_qr,
        ));
    } else if !up {
        foot = foot.child(button(
            &format!("channel-qr-retry-{name}"),
            "Try again",
            true,
            !state.channels_busy,
            move |s: &mut State| s.start_channel(&start_name),
        ));
    }
    foot
}

/// One box of the configure form, drawn from the field's own schema.
fn channel_edit_field(edit: &ChannelEdit) -> El {
    let key = edit.key.clone();
    let title = if edit.label.is_empty() {
        edit.key.clone()
    } else {
        edit.label.clone()
    };
    let title = if edit.required {
        format!("{title} *")
    } else {
        title
    };
    let mut field = col()
        .w_full()
        .gap(3.0)
        .child(label(title, 12.0, 600.0, TEXT));
    if edit.stored {
        field = field.child(label(
            "A value is stored. Leave blank to keep it.",
            11.0,
            450.0,
            MUTED,
        ));
    }
    let mut input = text_input(&edit.value, TextStyle::new(13.0, 450.0).lh(19.0))
        .key(format!("channel-field-{}", edit.key))
        .label(edit.label.clone())
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            if edit.stored {
                "Stored"
            } else if edit.required {
                "Required"
            } else {
                "Optional"
            },
            color(MUTED),
        )
        .on_edit(move |s: &mut State| s.channel_field(&key));
    if edit.secret {
        input = input.secure();
    }
    field.child(
        col()
            .w_full()
            .radius(6.0)
            .fill(color(BASE))
            .border_sides([1.0; 4], color(RULE))
            .child(input),
    )
}

/// Where the credentials come from, for an entrance still to get in: the
/// first question a reader has, answered above the boxes it is about, with
/// the console one press away.
fn channel_guide_row(name: &str) -> Option<El> {
    let url = channel_console_url(name)?;
    let said = crate::i18n::fill(
        "Create these in {name}'s developer console, then paste them below.",
        &[("name", &channel_label(name))],
    );
    let open = crate::i18n::localize("Open console".into());
    Some(
        row()
            .key("channel-guide")
            .w_full()
            .center_y()
            .gap(12.0)
            .px(10.0)
            .py(8.0)
            .radius(8.0)
            .fill(color(BASE))
            .border_sides([1.0; 4], color(RULE))
            .child(
                label(said, 11.5, 450.0, MUTED)
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap_anywhere(),
            )
            .child(
                row()
                    .key("channel-guide-open")
                    .role("button")
                    .label(open.as_str())
                    .focusable(true)
                    .h(30.0)
                    .px(11.0)
                    .center()
                    .radius(CTL_R)
                    .fill(color(PANEL))
                    .hover_fill(color(WASH))
                    .child(label(open.clone(), 12.0, 600.0, GOLD))
                    .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(url, tx)),
            ),
    )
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
mod trajectory_copy_tests {
    use super::trajectory_block_copy_text;
    use serde_json::json;

    #[test]
    fn a_block_copies_as_the_text_it_shows() {
        assert_eq!(
            trajectory_block_copy_text("text", &json!({"text": "hello"})),
            "hello"
        );
        assert_eq!(trajectory_block_copy_text("text", &json!("bare")), "bare");
        assert_eq!(
            trajectory_block_copy_text("json", &json!({"value": {"a": 1}})),
            "{\n  \"a\": 1\n}"
        );
        assert_eq!(
            trajectory_block_copy_text("key_values", &json!({"items": [{"key": "a", "value": 1}]})),
            "[\n  {\n    \"key\": \"a\",\n    \"value\": 1\n  }\n]"
        );
        assert_eq!(
            trajectory_block_copy_text("items", &json!({"items": []})),
            "[]"
        );
        assert_eq!(
            trajectory_block_copy_text("items", &json!({"other": 1})),
            "[]"
        );
    }
}

#[cfg(test)]
mod trajectory_label_tests {
    use super::{
        trajectory_availability, trajectory_block_title, trajectory_entry_by_id,
        trajectory_entry_by_span, trajectory_integrity,
    };
    use crate::app::State;
    use crate::protocol::TrajectoryEntry;

    #[test]
    fn a_known_block_id_reads_as_its_title() {
        assert_eq!(trajectory_block_title("content"), "Content");
        assert_eq!(trajectory_block_title("model"), "Model and parameters");
        assert_eq!(trajectory_block_title("block-1"), "block-1");
    }

    #[test]
    fn a_known_availability_code_reads_as_a_sentence() {
        assert_eq!(trajectory_availability("not_recorded"), "Not recorded");
        assert_eq!(
            trajectory_availability("truncated"),
            "Over the read limit; only part is shown"
        );
        assert_eq!(trajectory_availability("available"), "available");
    }

    #[test]
    fn an_integrity_code_reads_as_its_sentence() {
        assert_eq!(
            trajectory_integrity("artifact_missing"),
            "A recorded file is missing"
        );
        assert_eq!(
            trajectory_integrity("blob_truncated"),
            "A message blob is over the read limit"
        );
        assert_eq!(trajectory_integrity("artifact_unknown"), "artifact_unknown");
    }

    #[test]
    fn relation_targets_land_on_a_row_the_list_holds() {
        let mut state = State::default();
        state.trajectory_entries = Some(vec![
            TrajectoryEntry {
                entry_id: "entry-1".into(),
                trace_id: "trace-1".into(),
                span_id: "span-1".into(),
                ..Default::default()
            },
            TrajectoryEntry {
                entry_id: "entry-2".into(),
                trace_id: "trace-1".into(),
                span_id: "span-2".into(),
                ..Default::default()
            },
        ]);
        assert_eq!(
            trajectory_entry_by_id(&state, "entry-2").map(|entry| entry.entry_id.as_str()),
            Some("entry-2")
        );
        assert!(trajectory_entry_by_id(&state, "missing").is_none());
        assert_eq!(
            trajectory_entry_by_span(&state, "trace-1", "span-2")
                .map(|entry| entry.entry_id.as_str()),
            Some("entry-2")
        );
        assert!(trajectory_entry_by_span(&state, "trace-1", "span-404").is_none());
        assert!(trajectory_entry_by_span(&state, "", "span-2").is_none());
    }
}

#[cfg(test)]
mod task_words_tests {
    use super::{task_words, tasks_since};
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
    fn an_interrupted_node_is_counted_separately_from_cancelled_nodes() {
        crate::i18n::set_language("en");
        let snapshot = serde_json::from_value(serde_json::json!({
            "run_id": "run", "finalized": false,
            "summary": {"total":1,"cancelled":0},
            "files": [{"node":"step","status":"interrupted"}]
        }))
        .unwrap();
        assert_eq!(
            super::dag_summary(&snapshot),
            "1 node: 0 completed / 0 failed / 0 skipped / 0 cancelled / 1 interrupted"
        );
    }

    #[test]
    fn a_stopped_dag_without_a_final_manifest_cannot_be_interrupted_again() {
        for status in ["interrupted", "cancelled"] {
            assert_eq!(
                super::dag_run_state(false, Some(status)),
                ("Stopped", false)
            );
        }
        assert_eq!(
            super::dag_run_state(false, Some("running")),
            ("Running", true)
        );
        assert_eq!(
            super::dag_run_state(true, Some("running")),
            ("Finalized", false)
        );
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
    }

    #[test]
    fn a_card_says_its_state_and_how_long_it_held() {
        crate::i18n::set_language("en");
        let now = 100_000_000;
        assert_eq!(
            task_words(&card("needs_you", 0, now - 120_000, None), now).0,
            "Needs you \u{b7} 2m ago"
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
            "Idle \u{b7} 3h ago"
        );
    }
}

#[cfg(test)]
mod task_board_view_tests {
    use super::{
        TaskCounts, task_board_columns, task_card_label, task_category_word, task_counts,
        task_filter_at, task_offered_filters, task_visible_cards,
    };
    use crate::protocol::{TaskBoardCard, TaskBoards};

    fn card(session: &str, group: &str, category: &str, updated_at: i64) -> TaskBoardCard {
        TaskBoardCard {
            session_key: session.into(),
            session_title: "Chat a".into(),
            group_id: group.into(),
            title: format!("Task {group}"),
            summary: String::new(),
            status: category.into(),
            category: category.into(),
            created_at: 0,
            updated_at,
            running_since_ms: None,
            events: 1,
            sub_agents: 0,
        }
    }

    #[test]
    fn a_card_is_named_by_its_title_category_and_conversation() {
        crate::i18n::set_language("en");
        let one = card("web:a", "g1", "needs_you", 10);
        assert_eq!(task_category_word("needs_you"), "Needs you");
        assert_eq!(task_category_word("idle"), "Idle");
        assert_eq!(task_category_word("completed"), "Completed");
        assert_eq!(task_card_label(&one), "Task g1, Needs you, Chat a");
    }

    #[test]
    fn the_board_leaves_completed_out_until_asked_and_sorts_newest_first() {
        let board = TaskBoards {
            cards: vec![
                card("web:a", "old", "idle", 1),
                card("web:a", "done", "completed", 9),
                card("web:b", "new", "running", 5),
                card("web:a", "ask", "needs_you", 3),
            ],
            completed_count: 1,
            needs_you_count: 1,
        };
        let shown = task_visible_cards(&board, None, false);
        let ids: Vec<&str> = shown.iter().map(|c| c.group_id.as_str()).collect();
        assert_eq!(ids, vec!["new", "ask", "old"]);
        let with_completed = task_visible_cards(&board, None, true);
        let ids: Vec<&str> = with_completed.iter().map(|c| c.group_id.as_str()).collect();
        assert_eq!(ids, vec!["done", "new", "ask", "old"]);
        let narrowed = task_visible_cards(&board, Some("web:b"), false);
        let ids: Vec<&str> = narrowed.iter().map(|c| c.group_id.as_str()).collect();
        assert_eq!(ids, vec!["new"]);
    }

    #[test]
    fn the_columns_and_chips_follow_the_completed_switch() {
        assert_eq!(
            task_board_columns(false),
            vec!["needs_you", "running", "idle"]
        );
        assert_eq!(
            task_board_columns(true),
            vec!["needs_you", "running", "idle", "completed"]
        );
        assert_eq!(
            task_offered_filters(false),
            vec!["all", "needs_you", "running", "idle"]
        );
        assert_eq!(
            task_offered_filters(true),
            vec!["all", "needs_you", "running", "idle", "completed"]
        );
    }

    #[test]
    fn a_completed_chip_falls_back_to_all_when_the_switch_takes_it_away() {
        assert_eq!(task_filter_at("completed", false), "all");
        assert_eq!(task_filter_at("completed", true), "completed");
        assert_eq!(task_filter_at("running", false), "running");
        assert_eq!(task_filter_at("all", false), "all");
    }

    #[test]
    fn the_counts_cover_each_category_and_all_leaves_completed_out() {
        let board = TaskBoards {
            cards: vec![
                card("web:a", "ask", "needs_you", 1),
                card("web:a", "run", "running", 2),
                card("web:a", "rest", "idle", 3),
                card("web:a", "done", "completed", 4),
            ],
            completed_count: 1,
            needs_you_count: 1,
        };
        let shown = task_visible_cards(&board, None, false);
        let counts = task_counts(&shown);
        assert_eq!(
            counts,
            TaskCounts {
                needs_you: 1,
                running: 1,
                idle: 1,
                completed: 0,
            }
        );
        let all = task_visible_cards(&board, None, true);
        let counts = task_counts(&all);
        assert_eq!(counts.completed, 1);
        assert_eq!(counts.needs_you + counts.running + counts.idle, 3);
    }
}

#[cfg(test)]
mod phone_tests;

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
