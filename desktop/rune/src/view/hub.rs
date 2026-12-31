//! The connectors hub: the shared header, agent cards and their sheets, and
//! the channel entrances.

use super::*;

use crate::app::{
    AgentHealth, AgentHealthFrom, AgentShown, AgentTone, AgentVerdict, AgentVerdictAct,
    ChannelConnState, agent_ask_prompt, agent_ask_reason, agent_bad_of, agent_busy_verdict,
    agent_by, agent_effort_rungs, agent_family_of, agent_has_entry, agent_health, agent_install_of,
    agent_installation_view, agent_is_own, agent_one_line, agent_pending_label, agent_quiet,
    agent_refused_label, agent_refused_write, agent_shown, agent_test_age, agent_test_press_label,
    agent_testing, agent_verdict, agent_why, channel_conn_state, remedy_command, remedy_lead,
};

const HUB_CARD_GAP: f32 = 12.0;
const HUB_CARD_MIN: f32 = 200.0;
const HUB_DRAWER_W: f32 = 520.0;
const HUB_DRAWER_H: f32 = 500.0;
const HUB_PRIMARY_HOVER: Tone = Tone::pair(0x332d26, 0xffffff);

pub(super) fn hub_columns(width: f32) -> usize {
    let usable = width.max(0.0);
    for cols in (1u32..=4).rev() {
        let need = cols as f32 * HUB_CARD_MIN + (cols.saturating_sub(1)) as f32 * HUB_CARD_GAP;
        if usable >= need {
            return cols as usize;
        }
    }
    1
}

pub(super) fn hub_grid_tracks(cols: usize) -> Vec<rune::GridTrack> {
    (0..cols)
        .map(|_| rune::GridTrack::new(HUB_CARD_MIN, 1.0))
        .collect()
}

pub(super) fn hub_say(key: &str, fallback: &str) -> String {
    crate::i18n::shared(key).unwrap_or_else(|| fallback.to_owned())
}

pub(super) fn hub_fill(key: &str, fallback: &str, args: &[(&str, &str)]) -> String {
    if crate::i18n::shared(key).is_none() {
        return fallback.to_owned();
    }
    crate::i18n::shared_fill(key, args)
}

pub(super) fn drawer_height(layout: Layout) -> f32 {
    HUB_DRAWER_H.min(layout.height * 0.78).max(220.0)
}

pub(super) fn drawer_width(layout: Layout) -> f32 {
    HUB_DRAWER_W.min((layout.width - 32.0).max(240.0))
}

pub(super) fn hub_veil(card: El) -> El {
    super::detail_veil("hub-veil", card)
}

pub(super) fn icon_square(
    key: &str,
    icon: &'static Icon,
    name: &str,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let control = rune::row()
        .key(key)
        .role("button")
        .label(name)
        .help(name.to_owned())
        .focusable(enabled)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .disabled(!enabled)
        .size(24.0, 24.0)
        .center()
        .radius(7.0)
        .fill(color(RAISED))
        .hover_fill(color(SELECTED))
        .child(glyph(icon, 14.0, MUTED));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

pub(super) fn mini_button(
    key: &str,
    title: &str,
    primary: bool,
    danger: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    mini_button_busy(key, title, primary, danger, enabled, false, action)
}

pub(super) fn mini_button_busy(
    key: &str,
    title: &str,
    primary: bool,
    danger: bool,
    enabled: bool,
    spinning: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let ink = if primary {
        INK
    } else if danger {
        CLAY
    } else {
        TEXT
    };
    let fill_tone = if primary { TEXT } else { PAPER };
    let mut control = rune::row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .focusable(enabled)
        .disabled(!enabled)
        .h(28.0)
        .min_w(68.0)
        .px(12.0)
        .center()
        .gap(6.0)
        .radius(7.0)
        .fill(color(fill_tone))
        .border_sides(
            [1.0; 4],
            color(if primary {
                TEXT
            } else if danger {
                CLAY
            } else {
                RULE
            }),
        )
        .hover_fill(color(if primary { HUB_PRIMARY_HOVER } else { WASH }));
    if spinning {
        control = control.child(spinner(11.0, ink));
    }
    control = control.child(label(title.as_str(), 12.5, 600.0, ink));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn text_button(key: &str, title: &str, enabled: bool, action: impl Fn(&mut State) + 'static) -> El {
    let title = crate::i18n::localize(title.to_owned());
    let control = rune::row()
        .key(key)
        .role("button")
        .label(title.as_str())
        .focusable(enabled)
        .disabled(!enabled)
        .h(28.0)
        .min_w(68.0)
        .px(10.0)
        .center()
        .radius(7.0)
        .hover_fill(color(WASH))
        .child(label(title.as_str(), 12.5, 550.0, CLAY));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn tone_ink(tone: AgentTone) -> Tone {
    match tone {
        AgentTone::Busy | AgentTone::Warn => GOLD,
        AgentTone::Bad => CLAY,
        AgentTone::Good => GREEN,
        AgentTone::None => MUTED,
    }
}

fn agent_dot(tone: AgentTone, label: &str) -> El {
    let dot = el().size(7.0, 7.0).radius(3.5).label(label).role("img");
    match tone {
        AgentTone::Warn => dot.fill(color(PAPER)).border_sides([1.5; 4], color(GOLD)),
        AgentTone::Good => dot.fill(color(GREEN)),
        AgentTone::Bad => dot.fill(color(CLAY)),
        AgentTone::Busy => dot.fill(color(GOLD)),
        AgentTone::None => dot.fill(color(FAINT)),
    }
}

pub(super) fn mark_plate(state: &State, file: &str, size: f32, key: String, inner: f32) -> El {
    if let Some(pixels) = crate::brand::mark_image(state, file, inner) {
        return col()
            .key(key)
            .size(size, size)
            .center()
            .radius(size * 0.28)
            .fill(color(PLATE))
            .border_sides([1.0; 4], color(MARK_PLATE_LINE))
            .a11y_hidden()
            .child(el().size(inner, inner).pixels_fit(&pixels, SurfaceFit::Fit));
    }
    col()
        .key(key)
        .size(size, size)
        .center()
        .radius(size * 0.28)
        .fill(color(PLATE))
        .a11y_hidden()
        .child(glyph(&icons::AGENTS, size * 0.5, MUTED))
}

/// The brand tile an agent wears: its own animated drawing when it is one of
/// Raven's own, its mark on a plate for a third-party preset, and Mira's mark
/// with the agent's badge over it when the row reaches the agent through Mira.
pub(super) fn agent_tile(
    state: &State,
    row: &ExtAgentRow,
    size: f32,
    key: String,
    hovered: bool,
    plain: bool,
) -> El {
    let own = agent_is_own(row);
    if !plain && agent_family_of(row).is_some() {
        let base = mark_plate(state, "mirasim", size, format!("{key}-route"), size * 0.62);
        let badge_file = row
            .preset
            .as_deref()
            .and_then(|preset| crate::brand::mark_file(Some(preset), false, None))
            .unwrap_or("mirasim");
        let badge_size = (size * 0.42).max(12.0);
        let badge_inset = size - badge_size;
        let badge = mark_plate(
            state,
            badge_file,
            badge_size,
            format!("{key}-badge"),
            badge_size * 0.62,
        )
        .absolute(badge_inset, badge_inset)
        .offset(badge_size * 0.28, badge_size * 0.28);
        return col().key(key).size(size, size).child(base).child(badge);
    }
    if own && !plain {
        let moving = motion_allowed() && hovered;
        if let Some(file) = crate::brand::mark_file(row.preset.as_deref(), true, Some(&row.name))
            && let Some(pixels) =
                crate::brand::avatar_image(state, file, state.avatar_style, moving, size)
        {
            return col()
                .key(key)
                .size(size, size)
                .radius(size * 0.28)
                .clip_rounded(size * 0.28)
                .fill(color(PLATE))
                .border_sides([1.0; 4], color(MARK_PLATE_LINE))
                .a11y_hidden()
                .child(el().size(size, size).pixels_fit(&pixels, SurfaceFit::Fill));
        }
    }
    if let Some(file) = crate::brand::mark_file(row.preset.as_deref(), own, Some(row.name.as_str()))
    {
        return mark_plate(state, file, size, key, size * 0.62);
    }
    col()
        .key(key)
        .size(size, size)
        .center()
        .radius(size * 0.28)
        .fill(color(PLATE))
        .border_sides([1.0; 4], color(MARK_PLATE_LINE))
        .a11y_hidden()
        .child(glyph(&icons::AGENTS, size * 0.52, MUTED))
}

fn channel_mark_visual(state: &State, id: &str, size: f32, key: String) -> El {
    let plate = col()
        .key(key)
        .size(size, size)
        .center()
        .radius(size * 0.28)
        .clip_rounded(size * 0.28)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .a11y_hidden();
    if id == "email" {
        return plate.child(glyph(&icons::MAIL, size * 0.58, MUTED));
    }
    let Some((_, inset)) = crate::brand::channel_mark(id) else {
        return plate.child(glyph(&icons::CHANNEL_PLAIN, size * 0.58, MUTED));
    };
    if let Some(pixels) = crate::brand::channel_pixels(state, id, size) {
        if inset {
            return plate.child(
                el().size(size * 0.58, size * 0.58)
                    .pixels_fit(&pixels, SurfaceFit::Fit),
            );
        }
        return plate.child(
            el().size(size, size)
                .radius(size * 0.28)
                .clip_rounded(size * 0.28)
                .pixels_fit(&pixels, SurfaceFit::Fill),
        );
    }
    if inset {
        plate.child(glyph(&icons::CHANNEL_PLAIN, size * 0.58, MUTED))
    } else {
        plate
    }
}

fn hub_head_tabs(state: &State, current: ExtAgentsTab) -> El {
    let tabs = [
        (
            "extagents-tab-agents",
            "gui.hub.agents",
            "Agents",
            ExtAgentsTab::Agents,
        ),
        (
            "extagents-tab-channels",
            "gui.hub.channels",
            "Channels",
            ExtAgentsTab::Channels,
        ),
        (
            "extagents-tab-machines",
            "gui.hub.machines",
            "Machines",
            ExtAgentsTab::Machines,
        ),
    ];
    let mut row_tabs = rune::row()
        .key("hub-head")
        .role("tablist")
        .w_full()
        .gap(28.0)
        .pt(12.0)
        .mb(12.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT));
    for (key, label_key, fallback, tab) in tabs {
        let label_text = shared_word(label_key, fallback);
        let selected = tab == current;
        let mut item = col()
            .key(key)
            .role("tab")
            .label(label_text.as_str())
            .checked(selected)
            .focusable(true)
            .focus_ring(2.0, -1.0, color(FOCUS_WARM))
            .pb(9.0)
            .gap(7.0)
            .child(label(
                label_text.as_str(),
                16.0,
                600.0,
                if selected { TEXT } else { MUTED },
            ));
        item = if selected {
            item.child(el().w_full().h(2.0).radius(1.0).fill(color(FOCUS_WARM)))
        } else {
            item.child(el().w_full().h(2.0).fill(Color::TRANSPARENT))
        };
        row_tabs = row_tabs.child(item.on_press(move |s: &mut State| s.set_extagents_tab(tab)));
    }
    let _ = state;
    row_tabs
}

fn hub_subline(tab: ExtAgentsTab) -> String {
    let (key, fallback) = match tab {
        ExtAgentsTab::Agents => (
            "gui.page.agents_sub",
            "Raven coordinates the agents you connect: it delegates tasks, orchestrates the work and brings the results together.",
        ),
        ExtAgentsTab::Channels => (
            "gui.page.conn_sub",
            "Raven joins the chat apps you already use, so you can hand it work and get results back from WeChat, Feishu, Telegram and more.",
        ),
        ExtAgentsTab::Machines => (
            "gui.page.machines_sub",
            "The machines Raven can hand work to besides this computer: register one, put the node on it, then pick it when an agent is connected.",
        ),
    };
    shared_word(key, fallback)
}

pub(super) fn hub_page(state: &State, layout: Layout) -> El {
    let title = shared_word("gui.nav.hub", "Connectors");
    let mut inner = col()
        .key("hub-inner")
        .w_full()
        .h_full()
        .padding(24.0)
        .pb(0.0)
        .gap(0.0)
        .fill(color(PAGE));
    inner = inner.child(page_bar(
        title.as_str(),
        Vec::new(),
        "extagents-close",
        State::close_extagents,
    ));
    inner = inner.child(hub_head_tabs(state, state.extagents_tab));
    inner = inner.child(
        label(
            hub_subline(state.extagents_tab).as_str(),
            12.5,
            450.0,
            MUTED,
        )
        .wrap_anywhere()
        .mb(14.0),
    );
    let content_width = (layout.width - 48.0).max(200.0);
    let body = match state.extagents_tab {
        ExtAgentsTab::Agents => agents_module(state, content_width),
        ExtAgentsTab::Channels => channels_module(state, content_width),
        ExtAgentsTab::Machines => super::hub_machines::machines_module(state, content_width),
    };
    inner = inner.child(body);
    let mut root = col()
        .key("extagents-page")
        .w_full()
        .h_full()
        .fill(color(PAGE))
        .child(inner);
    if let Some(veil) = hub_drawer(state, layout) {
        root = root.child(veil);
    }
    root
}

fn hub_drawer(state: &State, layout: Layout) -> Option<El> {
    if state.agent_selected.is_some() {
        let name = state.agent_selected.as_deref()?;
        let row = state.agent_row(name)?;
        return Some(hub_veil(agent_sheet(state, row, layout)));
    }
    if let Some(family) = &state.agent_family_selected {
        return Some(hub_veil(family_sheet(state, family, layout)));
    }
    if state.channel_selected.is_some() {
        let name = state.channel_selected.as_deref()?;
        let row = state
            .channels
            .as_ref()?
            .iter()
            .find(|row| row.name == name)?;
        return Some(hub_veil(channel_sheet(state, row, layout)));
    }
    if state.machine_form.is_some() {
        return Some(hub_veil(super::hub_machines::machine_form_drawer(
            state, layout,
        )));
    }
    if let Some(id) = &state.machine_connect {
        let machine = state
            .machines
            .as_ref()
            .and_then(|rows| rows.iter().find(|row| &row.id == id))?;
        return Some(hub_veil(super::hub_machines::machine_connect_drawer(
            state, machine, layout,
        )));
    }
    if state.machine_selected.is_some() {
        let id = state.machine_selected.as_deref()?;
        let machine = state.machines.as_ref()?.iter().find(|row| row.id == id)?;
        return Some(hub_veil(super::hub_machines::machine_sheet(
            state, machine, layout,
        )));
    }
    None
}

// -- agents ----------------------------------------------------------------

fn agents_module(state: &State, width: f32) -> El {
    let cols = hub_columns(width);
    let mut body = col()
        .key("agents-module")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0);
    if let Some(error) = &state.error {
        body = body.child(
            label(error.as_str(), 12.5, 500.0, ERROR)
                .wrap_anywhere()
                .mb(10.0),
        );
    }
    let scanning = state.extagents_rows.is_none();
    let (all, on, avail, missing) = state.agent_filter_counts();
    let current = state.agent_filter;
    let tabs = [
        (
            AgentFilter::All,
            "agent-filter-all",
            "gui.filter.all",
            "All",
            all,
        ),
        (
            AgentFilter::On,
            "agent-filter-on",
            "gui.agent.g_on",
            "Connected",
            on,
        ),
        (
            AgentFilter::Avail,
            "agent-filter-avail",
            "gui.agent.g_avail",
            "Available",
            avail,
        ),
        (
            AgentFilter::Missing,
            "agent-filter-missing",
            "gui.agent.g_missing",
            "Not installed",
            missing,
        ),
    ];
    let mut row_tabs = rune::row()
        .key("extagents-tabs")
        .role("tablist")
        .w_full()
        .gap(4.0)
        .mb(16.0);
    for (tab, key, label_key, fallback, count) in tabs {
        let show = matches!(tab, AgentFilter::All | AgentFilter::On) || tab == current || count > 0;
        if !show {
            continue;
        }
        row_tabs = row_tabs.child(agent_filter_tab(
            key,
            shared_word(label_key, fallback).as_str(),
            count,
            tab == current,
            scanning,
            tab,
        ));
    }
    body = body.child(row_tabs);
    if scanning {
        body = body.child(wait_grid(cols, 8));
        return body;
    }
    let entries = state.agent_entries();
    if entries.is_empty() {
        let (key, fallback) = match current {
            AgentFilter::All | AgentFilter::On => ("gui.agent.none", "Nothing connected yet."),
            AgentFilter::Avail => ("gui.agent.none_avail", "Nothing left to connect."),
            AgentFilter::Missing => ("gui.agent.none_missing", "Everything is installed."),
        };
        body = body.child(panel_entrance(
            label(shared_word(key, fallback).as_str(), 12.5, 450.0, FAINT)
                .py(28.0)
                .key("agents-empty"),
        ));
        return body;
    }
    let mut grid = el()
        .key("extagents-grid")
        .w_full()
        .gap(HUB_CARD_GAP)
        .grid_columns(&hub_grid_tracks(cols))
        .pb(24.0);
    for entry in &entries {
        grid = grid.child(match entry {
            AgentGridEntry::Row(row) => agent_card(state, row),
            AgentGridEntry::Family {
                family,
                section,
                members,
            } => family_card(state, family, section, members),
        });
    }
    let scroll = col()
        .key("extagents-grid-scroll")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .child(panel_entrance(grid));
    body.child(scroll.scroll_bar_styled(overlay_bar()))
}

fn agent_filter_tab(
    key: &str,
    title: &str,
    count: usize,
    selected: bool,
    scanning: bool,
    tab: AgentFilter,
) -> El {
    let count = count.to_string();
    let count_text = crate::i18n::fill("({count})", &[("count", count.as_str())]);
    let aria = in_parens(title, count.as_str());
    let mut control = rune::row()
        .key(key)
        .role("tab")
        .label(aria.as_str())
        .checked(selected)
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .h(30.0)
        .px(12.0)
        .gap(5.0)
        .center()
        .radius(8.0)
        .fill(if selected {
            color(RAISED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(label(
            title,
            13.0,
            if selected { 550.0 } else { 450.0 },
            if selected { TEXT } else { MUTED },
        ));
    if scanning {
        control = control.child(el().w(14.0).h(10.0).radius(3.0).fill(color(RAISED)));
    } else {
        control = control.child(label(count_text.as_str(), 11.5, 450.0, FAINT));
    }
    control.on_press(move |s: &mut State| s.set_agent_filter(tab))
}

pub(super) fn wait_grid(cols: usize, count: usize) -> El {
    let mut grid = el()
        .key("extagents-wait-grid")
        .role("status")
        .label(shared_word("gui.agent.setup_scanning", "Scanning").as_str())
        .w_full()
        .gap(HUB_CARD_GAP)
        .grid_columns(&hub_grid_tracks(cols));
    for index in 0..count {
        grid = grid.child(
            col()
                .key(format!("wait-card-{index}"))
                .w_full()
                .min_h(104.0)
                .padding(14.0)
                .gap(12.0)
                .radius(12.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    rune::row()
                        .w_full()
                        .center_y()
                        .gap(10.0)
                        .child(el().size(32.0, 32.0).radius(9.0).fill(color(RAISED)))
                        .child(el().w(80.0).h(14.0).radius(5.0).fill(color(RAISED))),
                )
                .child(el().w_full().h(12.0).radius(5.0).fill(color(RAISED)))
                .child(el().w(70.0).h(12.0).radius(5.0).fill(color(RAISED))),
        );
    }
    grid
}

fn agent_card(state: &State, row: &ExtAgentRow) -> El {
    let name = row.name.clone();
    let shown = agent_shown(state, row);
    let health = agent_health(state, row);
    let verdict = if shown == AgentShown::Pending {
        agent_busy_verdict(agent_pending_label(state, row))
    } else {
        agent_verdict(state, row, shown, true).unwrap_or_else(|| agent_quiet(row, shown, &health))
    };
    let install = agent_installation_view(state, row);
    let selected = state.agent_selected.as_deref() == Some(name.as_str());
    let hovered = state.hover_agent.as_deref() == Some(name.as_str());
    let testing = agent_testing(state, row);
    let busy = state.agent_busy.as_deref() == Some(name.as_str());
    let mut top = rune::row()
        .w_full()
        .center_y()
        .gap(10.0)
        .min_h(32.0)
        .child(agent_tile(
            state,
            row,
            32.0,
            format!("agent-tile-{name}"),
            hovered,
            false,
        ))
        .child(
            rune::row()
                .grow(1.0)
                .min_w(0.0)
                .center_y()
                .gap(7.0)
                .child(label(name.as_str(), 14.0, 600.0, TEXT).truncate())
                .child(match (health.tone, health.from) {
                    (AgentTone::None, _) => el().size(0.0, 0.0),
                    (_, Some(AgentHealthFrom::Test)) if shown != AgentShown::On => {
                        el().size(0.0, 0.0)
                    }
                    (tone, _) => agent_dot(tone, health.label.as_str()),
                }),
        );
    let control = if let Some(view) = &install {
        if view.action
            && !state
                .agent_where
                .get(&name)
                .is_some_and(|(m, _)| !m.is_empty())
        {
            if view.busy {
                Some(
                    rune::row()
                        .size(24.0, 24.0)
                        .center()
                        .child(spinner(12.0, GOLD)),
                )
            } else {
                let label_text = if view.failed {
                    shared_word("gui.retry", "Retry")
                } else {
                    shared_word("gui.plug.install", "Install")
                };
                let icon = if view.failed {
                    &icons::RETRY
                } else {
                    &icons::DOWNLOAD
                };
                let owner = name.clone();
                Some(icon_square(
                    &format!("agent-card-install-{name}"),
                    icon,
                    label_text.as_str(),
                    !view.busy && !busy && !testing,
                    move |s: &mut State| s.install_agent(&owner),
                ))
            }
        } else {
            None
        }
    } else {
        None
    };
    let control = control.or_else(|| {
        if shown == AgentShown::Failed {
            let act = if verdict.act.is_empty() {
                shared_word("gui.retry", "Retry")
            } else {
                verdict.act.clone()
            };
            let owner = name.clone();
            Some(icon_square(
                &format!("agent-card-retry-{name}"),
                &icons::RETRY,
                act.as_str(),
                !busy && !testing,
                move |s: &mut State| s.retry_agent(&owner),
            ))
        } else if shown == AgentShown::Missing {
            let label_text = shared_word("gui.agent.go_install", "Install");
            let owner = name.clone();
            Some(icon_square(
                &format!("agent-card-install-{name}"),
                &icons::DOWNLOAD,
                label_text.as_str(),
                true,
                move |s: &mut State| s.open_agent(&owner),
            ))
        } else if shown == AgentShown::On && !verdict.busy && !verdict.quiet {
            let owner = name.clone();
            let act = verdict.act.clone();
            Some(icon_square(
                &format!("agent-card-retest-{name}"),
                &icons::RETRY,
                act.as_str(),
                matches!(verdict.on_act, AgentVerdictAct::Retest) && !busy,
                move |s: &mut State| {
                    if let Some(row) = s.agent_row(&owner).cloned() {
                        let source = crate::app::agent_source(&row);
                        s.test_agent(&owner, source);
                    }
                },
            ))
        } else if shown == AgentShown::Off
            && state
                .agent_row(&name)
                .is_some_and(|row| crate::app::agent_stage(row) == "unauthorized")
        {
            Some(
                label(
                    shared_word("gui.agent.unauthorized", "Sign-in needed").as_str(),
                    11.5,
                    450.0,
                    FAINT,
                )
                .key(format!("agent-card-tag-{name}")),
            )
        } else if shown == AgentShown::Off {
            let owner = name.clone();
            Some(icon_square(
                &format!("agent-card-connect-{name}"),
                &icons::PLUS,
                shared_word("gui.agent.connect", "Connect").as_str(),
                !busy,
                move |s: &mut State| s.connect_agent_row(&owner),
            ))
        } else {
            None
        }
    });
    if let Some(control) = control {
        top = top.child(control);
    }
    let mut one_line = rune::row()
        .w_full()
        .min_w(0.0)
        .gap(6.0)
        .py(10.0)
        .min_h(36.0);
    if let Some(machine) = row.machine.as_deref().filter(|id| !id.is_empty()) {
        one_line = one_line.child(machine_chip(machine));
    }
    one_line = one_line.child(
        label(agent_one_line(row).as_str(), 12.0, 450.0, MUTED)
            .grow(1.0)
            .min_w(0.0)
            .wrap_anywhere()
            .max_lines(2),
    );
    let foot = if let Some(view) = &install {
        if !view.label.is_empty() {
            install_foot(&name, view)
        } else {
            verdict_foot(&name, verdict)
        }
    } else {
        verdict_foot(&name, verdict)
    };
    col()
        .key(format!("agent-{name}"))
        .role("button")
        .label(name.as_str())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .w_full()
        .min_h(104.0)
        .padding(14.0)
        .gap(0.0)
        .radius(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(if selected { FOCUS_WARM } else { RULE }))
        .on_hover_change({
            let owner = name.clone();
            move |s: &mut State, inside: bool, _tx: &mut rune::Tx| {
                let next = if inside {
                    Some(owner.clone())
                } else if s.hover_agent.as_deref() == Some(owner.as_str()) {
                    None
                } else {
                    return;
                };
                if s.hover_agent != next {
                    s.hover_agent = next;
                }
            }
        })
        .child(top)
        .child(one_line)
        .child(foot)
        .on_press(move |s: &mut State| s.open_agent(&name))
}

fn machine_chip(id: &str) -> El {
    rune::row()
        .shrink()
        .h(16.0)
        .px(5.0)
        .gap(4.0)
        .center()
        .radius(5.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(LINE_SOFT))
        .help(hub_fill(
            "gui.agent.on_machine",
            "On the registered machine {id}",
            &[("id", id)],
        ))
        .child(glyph(&icons::MACHINE, 11.0, MUTED))
        .child(mono_label(id, 10.5, 450.0, MUTED))
}

fn verdict_foot(name: &str, verdict: AgentVerdict) -> El {
    let mut strip = rune::row()
        .key(format!("agent-foot-{name}"))
        .w_full()
        .h(30.0)
        .px(9.0)
        .center_y()
        .gap(6.0)
        .radius(7.0);
    if verdict.quiet {
        strip = strip.child(
            label(verdict.label.as_str(), 12.0, 450.0, FAINT)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    } else if verdict.busy {
        strip = strip
            .fill(color(GOLD).alpha(0.08))
            .child(spinner(11.0, GOLD))
            .child(label(verdict.label.as_str(), 12.0, 600.0, GOLD).truncate());
    } else {
        strip = strip
            .fill(color(CLAY).alpha(0.06))
            .child(label(verdict.label.as_str(), 12.0, 600.0, CLAY).truncate());
        if !verdict.why.is_empty() {
            strip = strip.child(label("\u{00b7}", 12.0, 450.0, FAINT)).child(
                label(verdict.why.as_str(), 12.0, 450.0, MUTED)
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate(),
            );
        }
    }
    strip
}

fn install_foot(name: &str, view: &crate::app::AgentInstallView) -> El {
    let ink = if view.failed {
        CLAY
    } else if view.busy {
        GOLD
    } else {
        FAINT
    };
    let mut strip = rune::row()
        .key(format!("agent-install-foot-{name}"))
        .w_full()
        .h(30.0)
        .px(if view.failed || view.busy { 9.0 } else { 0.0 })
        .center_y()
        .gap(6.0)
        .radius(7.0)
        .fill(if view.failed {
            color(CLAY).alpha(0.06)
        } else if view.busy {
            color(GOLD).alpha(0.08)
        } else {
            Color::TRANSPARENT
        });
    if view.busy {
        strip = strip.child(spinner(11.0, GOLD));
    }
    strip = strip.child(
        label(
            view.label.as_str(),
            12.0,
            if view.failed || view.busy {
                600.0
            } else {
                450.0
            },
            ink,
        )
        .truncate(),
    );
    if !view.detail.is_empty() {
        strip = strip.child(
            label(view.detail.as_str(), 12.0, 450.0, MUTED)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    }
    strip
}

fn family_card(
    state: &State,
    family: &'static str,
    section: &'static str,
    members: &[ExtAgentRow],
) -> El {
    let selected = state.agent_family_selected.as_deref() == Some(family);
    let name = shared_word("gui.agent.fam_mirasim", "Mira");
    let count = hub_fill(
        "gui.agent.fam_n",
        "{n} agents",
        &[("n", &members.len().to_string())],
    );
    let about = shared_word(
        "gui.agent.fam_mirasim_about",
        "Choose a coding agent and a model to connect through Mira.",
    );
    let pick = shared_word("gui.agent.fam_pick", "Pick an agent");
    col()
        .key(format!("agent-family-{family}-{section}"))
        .role("button")
        .label(dotted(&name, &count))
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .w_full()
        .min_h(104.0)
        .padding(14.0)
        .gap(0.0)
        .radius(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(if selected { FOCUS_WARM } else { RULE }))
        .child(
            rune::row()
                .w_full()
                .center_y()
                .gap(10.0)
                .min_h(32.0)
                .child(mark_plate(
                    state,
                    "mirasim",
                    32.0,
                    format!("family-tile-{section}"),
                    20.0,
                ))
                .child(label(name.as_str(), 14.0, 600.0, TEXT).grow(1.0).truncate())
                .child(label(count.as_str(), 11.5, 450.0, FAINT)),
        )
        .child(
            label(about.as_str(), 12.0, 450.0, MUTED)
                .wrap_anywhere()
                .py(10.0)
                .min_h(36.0),
        )
        .child(rune::row().w_full().h(30.0).center_y().child(label(
            pick.as_str(),
            12.0,
            450.0,
            MUTED,
        )))
        .on_press(move |s: &mut State| s.open_agent_family(family))
}

// -- the agent sheet -------------------------------------------------------

struct AgentNoteSpec {
    title: String,
    when: String,
    lead: String,
    command: String,
    then: String,
    note: String,
    raw: String,
    warn: bool,
    ask_key: &'static str,
    ask_reason: String,
}

fn remedy_note(
    row: &ExtAgentRow,
    remedy: &Remedy,
    press: &str,
    raw: &str,
    when: String,
    warn: bool,
    ask_key: &'static str,
) -> Option<AgentNoteSpec> {
    let kind = remedy.known_kind()?;
    let title = agent_bad_of(kind, &row.name);
    let command = remedy_command(kind, remedy).to_owned();
    let then = if command.is_empty() {
        String::new()
    } else {
        remedy.then.clone()
    };
    let lead = remedy_lead(kind, remedy, &row.name, press);
    let note = if matches!(kind, "sign_in" | "setup") {
        crate::app::agent_sign_in_note(row)
    } else {
        String::new()
    };
    let reason = agent_ask_reason(&title, raw, true);
    Some(AgentNoteSpec {
        title,
        when,
        lead,
        command,
        then,
        note,
        raw: raw.to_owned(),
        warn,
        ask_key,
        ask_reason: reason,
    })
}

fn agent_note(state: &State, row: &ExtAgentRow, shown: AgentShown) -> Option<AgentNoteSpec> {
    let name = row.name.as_str();
    let test_press = agent_test_press_label(row);
    if let Some(failed) = state.agent_failed.get(name) {
        let write = agent_refused_write(failed);
        let ask_key = if write == "connect" {
            "gui.agent.ask_connect"
        } else {
            "gui.agent.ask_fix"
        };
        let key_typed = state
            .agent_form
            .as_ref()
            .filter(|form| form.name == name)
            .is_some_and(|form| !form.api_key.text.trim().is_empty());
        let write_press = if key_typed {
            "Connect"
        } else if shown == AgentShown::Failed {
            "Retry"
        } else {
            "Connect"
        };
        if let Some(remedy) = failed.remedy.as_ref()
            && let Some(spec) = remedy_note(
                row,
                remedy,
                write_press,
                &failed.detail,
                String::new(),
                false,
                ask_key,
            )
        {
            return Some(spec);
        }
        let button = if write == "disconnect" {
            "Disconnect"
        } else if write == "save" {
            "Save"
        } else {
            write_press
        };
        let (title, lead) = match write {
            "save" => (
                shared_word("gui.agent.bad_save", "Change not saved"),
                shared_word(
                    "gui.agent.said_save",
                    "The server refused the change; its words are below.",
                ),
            ),
            "disconnect" => (
                hub_fill(
                    "gui.agent.bad_disconnect",
                    "{agent} disconnect failed",
                    &[("agent", name)],
                ),
                hub_fill(
                    "gui.agent.said_disconnect",
                    "The config could not be written; the server's words are below. Once that is fixed, press {button}.",
                    &[("button", button)],
                ),
            ),
            _ => (
                hub_fill(
                    "gui.agent.bad_connect",
                    "{agent} connection failed",
                    &[("agent", name)],
                ),
                hub_fill(
                    "gui.agent.said_connect",
                    "It did not answer the test. Its own words are below; fix that, then press {button}.",
                    &[("button", button)],
                ),
            ),
        };
        let reason = agent_ask_reason(&title, &failed.detail, false);
        return Some(AgentNoteSpec {
            title,
            when: String::new(),
            lead,
            command: String::new(),
            then: String::new(),
            note: String::new(),
            raw: failed.detail.clone(),
            warn: false,
            ask_key,
            ask_reason: reason,
        });
    }
    if row.last_test_ok == Some(false) {
        if test_press.is_empty() {
            return None;
        }
        let when = agent_test_age(row.last_test_at_ms, crate::clock::now_ms());
        let raw = row.last_test_detail.clone().unwrap_or_default();
        if let Some(remedy) = row.last_test_remedy.as_ref()
            && let Some(spec) = remedy_note(
                row,
                remedy,
                test_press,
                &raw,
                when.clone(),
                false,
                "gui.agent.ask_test",
            )
        {
            return Some(spec);
        }
        let title = shared_word("gui.agent.st_test_bad", "Test failed");
        let lead = hub_fill(
            "gui.agent.said_test",
            "Its own words are below; fix that, then press {button}.",
            &[("button", test_press)],
        );
        let reason = agent_ask_reason(&title, &raw, false);
        return Some(AgentNoteSpec {
            title,
            when,
            lead,
            command: String::new(),
            then: String::new(),
            note: String::new(),
            raw,
            warn: false,
            ask_key: "gui.agent.ask_test",
            ask_reason: reason,
        });
    }
    if shown == AgentShown::On && !row.builtin && row.probe_status == "attention" {
        let sign_in = row.needs_auth;
        let test_label = shared_word("gui.agent.test_label", "Test");
        let title = if sign_in {
            hub_fill(
                "gui.agent.bad_sign_in",
                "Sign in to {agent} first",
                &[("agent", name)],
            )
        } else {
            hub_fill(
                "gui.agent.warn_title",
                "{agent} is connected, but its check found a problem",
                &[("agent", name)],
            )
        };
        let lead = if sign_in {
            hub_fill(
                "gui.agent.fix_sign_in_bare",
                "Sign in to {agent} first, then press {button}.",
                &[("agent", name), ("button", test_label.as_str())],
            )
        } else {
            hub_fill(
                "gui.agent.warn_lead",
                "What the check found is below; once that is fixed, press {button}.",
                &[("button", test_label.as_str())],
            )
        };
        let note = if sign_in {
            crate::app::agent_sign_in_note(row)
        } else {
            String::new()
        };
        let raw = row.probe_detail.clone();
        let reason = agent_ask_reason(&title, &raw, sign_in);
        return Some(AgentNoteSpec {
            title,
            when: String::new(),
            lead,
            command: String::new(),
            then: String::new(),
            note,
            raw,
            warn: true,
            ask_key: "gui.agent.ask_check",
            ask_reason: reason,
        });
    }
    None
}

fn agent_say(
    state: &State,
    row: &ExtAgentRow,
    shown: AgentShown,
    health: &AgentHealth,
) -> (AgentTone, String, String, bool) {
    if agent_testing(state, row) {
        return (
            AgentTone::Busy,
            shared_word("gui.agent.testing_head", "Testing"),
            String::new(),
            true,
        );
    }
    let on = crate::app::agent_section(row) == "on";
    if shown == AgentShown::Pending {
        return (
            AgentTone::Busy,
            agent_pending_label(state, row),
            String::new(),
            false,
        );
    }
    if matches!(health.tone, AgentTone::Bad | AgentTone::Warn) {
        return (health.tone, health.label.clone(), String::new(), false);
    }
    if shown == AgentShown::Missing {
        return (
            AgentTone::None,
            shared_word("gui.agent.not_installed", "Not installed"),
            String::new(),
            false,
        );
    }
    if on {
        let when = if row.last_test_ok == Some(true) && row.last_test_at_ms.is_some() {
            let ago = agent_test_age(row.last_test_at_ms, crate::clock::now_ms());
            hub_fill(
                "gui.agent.st_tested_ago",
                "Last test passed {ago}",
                &[("ago", &ago)],
            )
        } else if !row.builtin && row.last_test_ok.is_none() {
            shared_word("gui.agent.test_never", "Never tested")
        } else {
            String::new()
        };
        return (
            AgentTone::Good,
            shared_word("gui.agent.g_on", "Connected"),
            when,
            false,
        );
    }
    if crate::app::agent_stage(row) == "unauthorized" {
        return (
            AgentTone::Warn,
            shared_word("gui.agent.unauthorized", "Sign-in needed"),
            String::new(),
            false,
        );
    }
    (
        AgentTone::None,
        shared_word("gui.agent.st_off", "Not connected"),
        String::new(),
        false,
    )
}

fn agent_note_block(state: &State, name: &str, spec: &AgentNoteSpec, actions: El) -> El {
    let ink = if spec.warn { GOLD } else { CLAY };
    let mut panel = col()
        .key("agent-note")
        .role("status")
        .w_full()
        .gap(6.0)
        .padding(12.0)
        .radius(12.0)
        .fill(color(if spec.warn { GOLD } else { CLAY }).alpha(0.05))
        .border_sides([1.0; 4], color(ink).alpha(0.28))
        .child(
            rune::row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(
                    label(spec.title.as_str(), 13.0, 600.0, ink)
                        .key("agent-note-title")
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                )
                .child(if spec.when.is_empty() {
                    el().size(0.0, 0.0)
                } else {
                    label(spec.when.as_str(), 11.5, 450.0, FAINT).key("agent-note-when")
                })
                .child(
                    rune::row()
                        .key("agent-hand-raven")
                        .role("button")
                        .label(
                            shared_word("gui.agent.ask_raven", "Hand it to Raven \u{2192}")
                                .as_str(),
                        )
                        .focusable(true)
                        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
                        .h(24.0)
                        .px(7.0)
                        .center()
                        .radius(6.0)
                        .hover_fill(color(WASH))
                        .child(label(
                            shared_word("gui.agent.ask_raven", "Hand it to Raven \u{2192}")
                                .as_str(),
                            12.0,
                            550.0,
                            TEXT,
                        ))
                        .on_press({
                            let prompt = agent_ask_prompt(spec.ask_key, name, &spec.ask_reason);
                            move |s: &mut State| s.hand_agent_to_raven(&prompt)
                        }),
                ),
        )
        .child(
            label(spec.lead.as_str(), 12.5, 450.0, TEXT)
                .key("agent-note-lead")
                .wrap_anywhere(),
        );
    if !spec.command.is_empty() {
        let copied = state.agent_copied.as_deref() == Some(spec.command.as_str());
        let mut cmd = col().w_full().gap(8.0);
        if !spec.then.is_empty() {
            cmd = cmd.child(label(
                shared_word("gui.agent.fix_step_run", "Run in a terminal:").as_str(),
                11.5,
                500.0,
                MUTED,
            ));
        }
        cmd = cmd.child(
            rune::row()
                .key("agent-note-cmd")
                .w_full()
                .center_y()
                .gap(8.0)
                .padding(7.0)
                .radius(8.0)
                .fill(color(SURFACE))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    mono_label(spec.command.as_str(), 11.5, 450.0, TEXT)
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                )
                .child(agent_copy_button(
                    "agent-note-copy",
                    spec.command.clone(),
                    copied,
                )),
        );
        if !spec.then.is_empty() {
            let then_copied = state.agent_copied.as_deref() == Some(spec.then.as_str());
            cmd = cmd
                .child(label(
                    shared_word("gui.agent.fix_step_type", "Then type:").as_str(),
                    11.5,
                    500.0,
                    MUTED,
                ))
                .child(
                    rune::row()
                        .key("agent-note-then")
                        .w_full()
                        .center_y()
                        .gap(8.0)
                        .padding(7.0)
                        .radius(8.0)
                        .fill(color(SURFACE))
                        .border_sides([1.0; 4], color(RULE))
                        .child(
                            mono_label(spec.then.as_str(), 11.5, 450.0, TEXT)
                                .grow(1.0)
                                .min_w(0.0)
                                .wrap_anywhere(),
                        )
                        .child(agent_copy_button(
                            "agent-note-then-copy",
                            spec.then.clone(),
                            then_copied,
                        )),
                );
        }
        panel = panel.child(cmd);
    }
    if !spec.note.is_empty() {
        panel = panel.child(
            label(spec.note.as_str(), 12.0, 450.0, MUTED)
                .key("agent-note-about")
                .wrap_anywhere(),
        );
    }
    if !spec.raw.is_empty() {
        panel = panel.child(
            col()
                .w_full()
                .gap(4.0)
                .child(label(
                    shared_word(
                        if spec.warn {
                            "gui.agent.probe_raw"
                        } else {
                            "gui.agent.fix_raw"
                        },
                        if spec.warn {
                            "What the check found"
                        } else {
                            "Original error"
                        },
                    )
                    .as_str(),
                    11.5,
                    450.0,
                    FAINT,
                ))
                .child(
                    col()
                        .key("agent-note-raw")
                        .w_full()
                        .padding(8.0)
                        .radius(7.0)
                        .fill(color(SURFACE))
                        .border_sides([1.0; 4], color(LINE_SOFT))
                        .child(mono_label(spec.raw.as_str(), 11.5, 450.0, MUTED).wrap_anywhere()),
                ),
        );
    }
    panel.child(
        rune::row()
            .key("agent-note-actions")
            .w_full()
            .flex_wrap()
            .gap(8.0)
            .pt(4.0)
            .child(actions),
    )
}

fn agent_sheet(state: &State, row: &ExtAgentRow, layout: Layout) -> El {
    let name = row.name.clone();
    let width = drawer_width(layout);
    let height = drawer_height(layout);
    let shown = agent_shown(state, row);
    let health = agent_health(state, row);
    let install = agent_installation_view(state, row);
    let testing = agent_testing(state, row);
    let stage = crate::app::agent_stage(row);
    let pending = shown == AgentShown::Pending;
    let key_typed = state
        .agent_form
        .as_ref()
        .filter(|form| form.name == name)
        .is_some_and(|form| !form.api_key.text.trim().is_empty());
    let key_missing = stage == "key";
    let busy = state.agent_busy.as_deref() == Some(name.as_str());
    let verb = if key_typed {
        shared_word("gui.agent.connect", "Connect")
    } else if shown == AgentShown::Failed {
        shared_word("gui.retry", "Retry")
    } else {
        shared_word("gui.agent.connect", "Connect")
    };
    let press = if key_typed {
        verb.clone()
    } else if testing || shown == AgentShown::Pending {
        agent_pending_label(state, row)
    } else {
        agent_test_press_label(row).to_owned()
    };
    let note = agent_note(state, row, shown);

    let mut actions = rune::row().gap(8.0).flex_wrap().center_y();
    let install_action = install.as_ref().filter(|view| {
        view.action
            && !state
                .agent_where
                .get(&name)
                .is_some_and(|(m, _)| !m.is_empty())
    });
    if let Some(view) = install_action {
        let label_text = if view.busy {
            view.label.clone()
        } else if view.failed {
            shared_word("gui.retry", "Retry")
        } else {
            shared_word("gui.plug.install", "Install")
        };
        let owner = name.clone();
        actions = actions.child(mini_button(
            "agent-install",
            label_text.as_str(),
            true,
            false,
            !view.busy && !busy && !testing,
            move |s: &mut State| s.install_agent(&owner),
        ));
    } else if shown == AgentShown::Missing {
        let checking =
            state.extagents_busy && state.agent_recheck.as_deref() == Some(name.as_str());
        let label_text = shared_word(
            if checking {
                "gui.agent.checking"
            } else {
                "gui.agent.recheck"
            },
            if checking { "Checking" } else { "Check again" },
        );
        let owner = name.clone();
        actions = actions.child(mini_button(
            "agent-recheck",
            label_text.as_str(),
            true,
            false,
            !state.extagents_busy,
            move |s: &mut State| s.recheck_agent(&owner),
        ));
        let picked_machine = state
            .agent_where
            .get(&name)
            .filter(|(id, _)| !id.is_empty())
            .and_then(|(id, _)| {
                state
                    .machines
                    .as_ref()
                    .and_then(|rows| rows.iter().find(|machine| &machine.id == id))
            });
        let offers_machines = !row.configured
            && !row.builtin
            && !row.vendored
            && state
                .machines
                .as_ref()
                .is_some_and(|rows| rows.iter().any(|m| m.transport == "ssh"));
        if offers_machines && let Some(machine) = picked_machine {
            let connect_label = hub_fill(
                "gui.machine.connect_on",
                "Connect on {name}",
                &[("name", &machine.name)],
            );
            let owner = name.clone();
            actions = actions.child(mini_button_busy(
                "agent-connect-machine",
                connect_label.as_str(),
                true,
                false,
                !busy,
                busy,
                move |s: &mut State| s.connect_agent_row(&owner),
            ));
        }
    } else if shown == AgentShown::On {
        if !row.builtin {
            if testing {
                let owner = name.clone();
                actions = actions.child(mini_button(
                    "agent-test-stop",
                    shared_word("gui.stop", "Stop").as_str(),
                    false,
                    true,
                    !busy || state.agent_test.is_some(),
                    move |s: &mut State| s.cancel_agent_test(&owner),
                ));
            } else {
                let test_label = if row.last_test_ok == Some(false) {
                    shared_word("gui.agent.test_again", "Test again")
                } else {
                    shared_word("gui.agent.test_label", "Test")
                };
                let primary = row.last_test_ok == Some(false);
                let owner = name.clone();
                actions = actions.child(mini_button(
                    "agent-test",
                    test_label.as_str(),
                    primary,
                    false,
                    !busy,
                    move |s: &mut State| {
                        if let Some(row) = s.agent_row(&owner).cloned() {
                            let source = crate::app::agent_source(&row);
                            s.test_agent(&owner, source);
                        }
                    },
                ));
            }
        }
    } else if stage == "unauthorized" && shown == AgentShown::Off {
        if testing {
            let owner = name.clone();
            actions = actions.child(mini_button(
                "agent-test-stop",
                shared_word("gui.stop", "Stop").as_str(),
                false,
                true,
                true,
                move |s: &mut State| s.cancel_agent_test(&owner),
            ));
        } else {
            let owner = name.clone();
            actions = actions.child(mini_button(
                "agent-test",
                shared_word("gui.agent.test_label", "Test").as_str(),
                false,
                false,
                !busy,
                move |s: &mut State| {
                    if let Some(row) = s.agent_row(&owner).cloned() {
                        let source = crate::app::agent_source(&row);
                        s.test_agent(&owner, source);
                    }
                },
            ));
        }
    } else {
        let label_text = if pending {
            agent_pending_label(state, row)
        } else {
            verb.clone()
        };
        let enabled = !pending && !(key_missing && !key_typed);
        let owner = name.clone();
        let key_value = state
            .agent_form
            .as_ref()
            .map(|form| form.api_key.text.trim().to_owned())
            .unwrap_or_default();
        let is_failed = shown == AgentShown::Failed;
        if enabled {
            actions = actions.child(mini_button(
                "agent-connect",
                label_text.as_str(),
                true,
                false,
                true,
                move |s: &mut State| {
                    if key_typed {
                        s.save_agent_key(&owner, &key_value);
                    } else if is_failed {
                        s.retry_agent(&owner);
                    } else {
                        s.connect_agent_row(&owner);
                    }
                },
            ));
        } else {
            actions = actions.child(mini_button(
                "agent-connect",
                label_text.as_str(),
                true,
                false,
                false,
                |_s: &mut State| {},
            ));
        }
    }

    let strip = if let Some(spec) = &note {
        agent_note_block(state, &name, spec, actions)
    } else {
        let (tone, word, when, spin) = agent_say(state, row, shown, &health);
        let ink = tone_ink(tone);
        rune::row()
            .key("agent-stat")
            .role("status")
            .w_full()
            .min_h(52.0)
            .padding(10.0)
            .pl(14.0)
            .gap(12.0)
            .center_y()
            .radius(12.0)
            .fill(
                color(match tone {
                    AgentTone::Good => GREEN,
                    AgentTone::Busy | AgentTone::Warn => GOLD,
                    AgentTone::Bad => CLAY,
                    AgentTone::None => PAPER,
                })
                .alpha(match tone {
                    AgentTone::Good => 0.07,
                    AgentTone::Busy | AgentTone::Warn => 0.06,
                    AgentTone::Bad => 0.05,
                    AgentTone::None => 1.0,
                }),
            )
            .border_sides(
                [1.0; 4],
                color(if tone == AgentTone::None { RULE } else { ink }).alpha(0.22),
            )
            .child(
                rune::row()
                    .grow(1.0)
                    .min_w(0.0)
                    .center_y()
                    .gap(11.0)
                    .child(if spin {
                        spinner(13.0, GOLD)
                    } else {
                        agent_dot(tone, word.as_str())
                    })
                    .child(
                        col()
                            .gap(1.0)
                            .child(label(word.as_str(), 13.0, 600.0, ink).wrap_anywhere())
                            .child(if when.is_empty() {
                                el().size(0.0, 0.0)
                            } else {
                                label(when.as_str(), 11.5, 450.0, FAINT)
                            }),
                    ),
            )
            .child(actions)
    };

    let header = rune::row()
        .w_full()
        .center_y()
        .gap(12.0)
        .padding(20.0)
        .pb(0.0)
        .pr(16.0)
        .child(agent_tile(
            state,
            row,
            46.0,
            "agent-sheet-tile".into(),
            state.hover_agent.as_deref() == Some(name.as_str()),
            false,
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(mono_label(name.as_str(), 16.0, 600.0, TEXT).truncate())
                .child(if agent_by(row).is_empty() {
                    el().size(0.0, 0.0)
                } else {
                    label(agent_by(row).as_str(), 12.0, 450.0, FAINT)
                }),
        )
        .child(icon_square(
            "agent-sheet-close",
            &icons::CLOSE,
            shared_word("gui.close", "Close").as_str(),
            true,
            State::close_agent_sheet,
        ));

    let mut body = col()
        .key("agent-sheet-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .padding(18.0)
        .pt(14.0)
        .gap(16.0)
        .child(strip);
    if let Some(view) = &install {
        if !view.label.is_empty() && !view.busy {
            body = body.child(install_status_block(view));
        }
    }
    if shown == AgentShown::Missing {
        if !row.description.is_empty() {
            body = body.child(
                label(row.description.as_str(), 12.5, 450.0, TEXT)
                    .key("agent-about")
                    .wrap_anywhere(),
            );
        }
        if let Some(block) = agent_install_block(state, row, &press) {
            body = body.child(block);
        }
        if state.agent_still_missing.iter().any(|item| item == &name) && !state.extagents_busy {
            body = body.child(
                label(
                    shared_word("gui.agent.still_missing", "Still not found on this machine")
                        .as_str(),
                    12.0,
                    500.0,
                    CLAY,
                )
                .key("agent-still-missing"),
            );
        }
        let offers_machines = !row.configured
            && !row.builtin
            && !row.vendored
            && state
                .machines
                .as_ref()
                .is_some_and(|rows| rows.iter().any(|m| m.transport == "ssh"));
        if offers_machines {
            body = body.child(
                label(
                    shared_word(
                        "gui.machine.missing_but_machine",
                        "Not installed on this computer, but it can run on a registered machine where it is installed and signed in.",
                    )
                    .as_str(),
                    12.5,
                    450.0,
                    MUTED,
                )
                .key("agent-missing-machine")
                .wrap_anywhere(),
            );
        }
        if let Some(block) = agent_where_field(state, row) {
            body = body.child(block);
        }
    } else {
        if crate::app::agent_route_no_picture(row) {
            body = body.child(
                label(
                    shared_word(
                        "gui.agent.route_no_picture",
                        "Deck generation is unavailable: no image search tool is configured. Set a search API with image search, or a Serper key.",
                    )
                    .as_str(),
                    12.0,
                    500.0,
                    CLAY,
                )
                .wrap_anywhere(),
            );
        }
        body = body.child(agent_good_at(state, row));
        let has_where = !row.configured && !row.builtin && !row.vendored;
        let has_key = row.kind == "openai" && stage != "live" && stage != "stale";
        let has_effort = !row.effort_choices.is_empty() && agent_has_entry(row);
        if !row.model_source.is_empty() || has_where || has_key || has_effort {
            let mut group = col().key("agent-sheet-group").w_full().gap(0.0);
            if !row.model_source.is_empty() {
                group = group.child(agent_model_field(state, row));
            }
            if let Some(field) = agent_where_field(state, row) {
                group = group.child(field);
            }
            if has_key {
                group = group.child(agent_key_field(state, row));
            }
            if has_effort {
                group = group.child(agent_effort_field(state, row));
            }
            body = body.child(
                col()
                    .w_full()
                    .radius(12.0)
                    .fill(color(PAPER))
                    .border_sides([1.0; 4], color(LINE_SOFT))
                    .child(group),
            );
        }
        if shown == AgentShown::On && !row.builtin {
            let owner = name.clone();
            body = body.child(
                rune::row()
                    .key("agent-disconnect")
                    .role("button")
                    .label(shared_word("gui.agent.disconnect", "Disconnect").as_str())
                    .focusable(!busy)
                    .disabled(busy)
                    .w_full()
                    .h(40.0)
                    .px(14.0)
                    .center_y()
                    .radius(12.0)
                    .fill(color(PAPER))
                    .border_sides([1.0; 4], color(LINE_SOFT))
                    .hover_fill(color(WASH))
                    .child(label(
                        shared_word("gui.agent.disconnect", "Disconnect").as_str(),
                        13.0,
                        450.0,
                        CLAY,
                    ))
                    .on_press(move |s: &mut State| s.toggle_agent(&owner, false)),
            );
        }
        if !row.builtin {
            let owner = name.clone();
            let remove_label = crate::i18n::localize("Remove".into());
            body = body.child(
                rune::row()
                    .key("agent-remove")
                    .role("button")
                    .label(remove_label.as_str())
                    .focusable(!busy)
                    .disabled(busy)
                    .w_full()
                    .h(36.0)
                    .px(14.0)
                    .center_y()
                    .radius(12.0)
                    .fill(color(PAPER))
                    .border_sides([1.0; 4], color(LINE_SOFT))
                    .hover_fill(color(WASH))
                    .child(label(remove_label.as_str(), 13.0, 450.0, CLAY))
                    .on_press(move |s: &mut State| s.ask_remove_agent(&owner)),
            );
        }
    }
    body = body.scroll_bar_styled(overlay_bar());

    col()
        .key("agent-detail")
        .role("dialog")
        .label(name.as_str())
        .modal(true, State::close_agent_sheet)
        .w(width)
        .h(height)
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(PANEL))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .child(header)
        .child(body)
}

fn install_status_block(view: &crate::app::AgentInstallView) -> El {
    let mut block = col()
        .key("agent-install-status")
        .role(if view.failed { "alert" } else { "status" })
        .w_full()
        .gap(4.0)
        .padding(8.0)
        .radius(8.0)
        .fill(color(PAPER));
    let ink = if view.failed { CLAY } else { MUTED };
    let mut line = rune::row().gap(7.0).center_y();
    if view.busy {
        line = line.child(spinner(12.0, GOLD));
    }
    line = line.child(label(view.label.as_str(), 12.0, 500.0, ink));
    block = block.child(line);
    if !view.detail.is_empty() {
        block = block.child(label(view.detail.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
    }
    if view.failed && !view.raw.is_empty() {
        block = block
            .child(label(
                shared_word("gui.agent.fix_raw", "Original error").as_str(),
                11.5,
                450.0,
                FAINT,
            ))
            .child(
                col()
                    .w_full()
                    .padding(7.0)
                    .radius(6.0)
                    .fill(color(SURFACE))
                    .border_sides([1.0; 4], color(LINE_SOFT))
                    .child(mono_label(view.raw.as_str(), 11.5, 450.0, MUTED).wrap_anywhere()),
            );
    }
    block
}

fn agent_install_block(state: &State, row: &ExtAgentRow, _press: &str) -> Option<El> {
    let source = agent_install_of(row);
    if source.site.is_none() && source.cmd.is_none() {
        return None;
    }
    let name = row.name.clone();
    let mut block = col().key("agent-install-block").w_full().gap(8.0);
    if source.node {
        let button = shared_word("gui.agent.recheck", "Check again");
        block = block.child(
            label(
                hub_fill(
                    "gui.agent.needs_node",
                    "{agent} runs through npx, which comes with Node.js, and npx was not found on this machine. Install Node.js, then press {button}.",
                    &[("agent", &name), ("button", &button)],
                )
                .as_str(),
                12.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    block = block.child(label(
        shared_word("gui.plug.install", "Install").as_str(),
        12.0,
        450.0,
        MUTED,
    ));
    if let Some(note) = source.note {
        block =
            block.child(label(hub_say(note, note).as_str(), 12.5, 450.0, MUTED).wrap_anywhere());
    }
    if let Some(cmd) = source.cmd {
        let copied = state.agent_copied.as_deref() == Some(cmd);
        block = block.child(
            rune::row()
                .key("agent-install-cmd")
                .w_full()
                .center_y()
                .gap(8.0)
                .padding(7.0)
                .radius(8.0)
                .fill(color(SURFACE))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    mono_label(cmd, 11.5, 450.0, TEXT)
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                )
                .child(agent_copy_button(
                    "agent-install-copy",
                    cmd.to_owned(),
                    copied,
                )),
        );
    }
    if let Some(site) = source.site {
        let url = format!("https://{site}");
        block = block.child(
            rune::row()
                .key("agent-install-site")
                .role("link")
                .label(site)
                .focusable(true)
                .gap(5.0)
                .center_y()
                .child(label(site, 12.5, 450.0, LINK))
                .child(glyph(&icons::EXTERNAL, 12.0, LINK))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&url, tx)),
        );
    }
    Some(block)
}

fn agent_good_at(state: &State, row: &ExtAgentRow) -> El {
    let name = row.name.clone();
    let saved = if row.builtin {
        row.description.clone()
    } else {
        state
            .agent_drafts
            .get(&name)
            .cloned()
            .filter(|text| !text.trim().is_empty())
            .unwrap_or_else(|| row.description.clone())
    };
    let label_key = shared_word("gui.agent.good_at", "What it is good at");
    let mut panel = col()
        .key("agent-field-description")
        .w_full()
        .gap(6.0)
        .child(label(label_key.as_str(), 12.0, 450.0, MUTED).px(2.0));
    if row.builtin || state.agent_form.is_none() {
        panel = panel.child(
            col()
                .w_full()
                .padding(10.0)
                .pl(13.0)
                .radius(12.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(LINE_SOFT))
                .child(
                    label(saved.as_str(), 13.0, 450.0, TEXT)
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
        return panel;
    }
    let input = text_input(
        &state
            .agent_form
            .as_ref()
            .map(|form| form.description.clone())
            .unwrap_or_default(),
        TextStyle::new(13.0, 450.0).lh(20.8),
    )
    .key("agent-description")
    .label(label_key.clone())
    .w_full()
    .h(88.0)
    .px(13.0)
    .py(10.0)
    .radius(12.0)
    .color(color(TEXT))
    .fill(color(PAPER))
    .border_sides([1.0; 4], color(LINE_SOFT))
    .placeholder(
        shared_word("gui.agent.about_none", "No description yet"),
        color(FAINT),
    )
    .on_edit(|s: &mut State| s.agent_description_edit())
    .on_focus_change(|s: &mut State, focused, _| {
        if !focused {
            s.commit_agent_description();
        }
    });
    panel.child(input).child(
        label(
            hub_fill(
                "gui.agent.good_at_hint",
                "Raven reads this when it decides what to hand {agent}.",
                &[("agent", &name)],
            )
            .as_str(),
            11.5,
            450.0,
            FAINT,
        )
        .key("agent-description-hint")
        .wrap_anywhere(),
    )
}

fn field_row(key: &str, label_key: &str, control: El) -> El {
    rune::row()
        .key(key)
        .w_full()
        .min_h(50.0)
        .padding(8.0)
        .pl(14.0)
        .gap(12.0)
        .center_y()
        .child(label(label_key, 13.0, 450.0, TEXT).w(76.0).shrink())
        .child(control.grow(1.0).min_w(0.0))
}

fn agent_model_field(state: &State, row: &ExtAgentRow) -> El {
    let name = row.name.clone();
    let source = row.model_source.as_str();
    let own = agent_is_own(row);
    let fixed = source == "fixed";
    let pending_entry = !agent_has_entry(row);
    let menuless = fixed || (source == "agent" && row.model_choices.is_empty());
    let current = state.agent_model(row).map(str::to_owned);
    let shown = if fixed {
        None
    } else {
        crate::app::agent_shown_model(state, row, current.as_deref())
    };
    let unset_key = if own && !fixed {
        ("gui.agent.model_follow", "Follows the main Raven")
    } else if menuless {
        ("gui.agent.model_managed", "Managed by itself")
    } else {
        ("gui.agent.model_own_default", "Its own default")
    };
    let busy = state.agent_busy.as_deref() == Some(name.as_str()) || pending_entry;
    let change = shared_word("gui.agent.model_change", "Change the model");
    let mut pill_btn = rune::row()
        .key("agent-model-toggle")
        .role("button")
        .label(change.as_str())
        .focusable(!menuless && !busy)
        .disabled(menuless || busy)
        .grow(1.0)
        .min_w(0.0)
        .h(34.0)
        .px(10.0)
        .gap(7.0)
        .center_y()
        .radius(CTL_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH));
    if let Some(shown) = &shown {
        pill_btn = pill_btn.child(
            mono_label(shown.id.as_str(), 12.5, 600.0, TEXT)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
        if !shown.by.is_empty() {
            pill_btn = pill_btn.child(label(shown.by.as_str(), 11.5, 450.0, FAINT).truncate());
        }
    } else {
        pill_btn = pill_btn.child(
            label(
                shared_word(unset_key.0, unset_key.1).as_str(),
                12.5,
                450.0,
                MUTED,
            )
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
        );
    }
    if !menuless {
        pill_btn = pill_btn.child(glyph(&icons::CHEVRON_DOWN, 12.0, FAINT));
    }
    if !menuless && !busy {
        pill_btn = pill_btn.on_press(|s: &mut State, tx: &mut rune::Tx| {
            let opening = !s.agent_model_open;
            s.toggle_agent_model_list();
            if opening {
                tx.focus("agent-model-picker-search", true);
            }
        });
    }
    let mut pill_row = rune::row()
        .grow(1.0)
        .min_w(0.0)
        .center_y()
        .gap(6.0)
        .child(pill_btn);
    if shown.is_some() {
        let clear_label = shared_word("gui.agent.model_clear", "Back to the default model");
        let owner = name.clone();
        pill_row = pill_row.child(icon_square(
            "agent-model-clear",
            &icons::CLOSE,
            clear_label.as_str(),
            !busy,
            move |s: &mut State| {
                if let Some(row) = s.agent_row(&owner).cloned() {
                    if agent_has_entry(&row) {
                        s.set_agent_model(&owner, None);
                    } else {
                        s.pick_agent_model(&owner, None, None);
                    }
                }
            },
        ));
    }
    if source == "agent" {
        let refreshing = state.agent_menu_pending.contains(&name);
        let label_text = shared_word("gui.agent.model_refresh", "Refresh the model list");
        let owner = name.clone();
        let refresh = rune::row()
            .key("agent-model-refresh")
            .role("button")
            .label(label_text.as_str())
            .help(label_text.clone())
            .focusable(!refreshing && !busy)
            .disabled(refreshing || busy)
            .size(28.0, 28.0)
            .center()
            .radius(8.0)
            .hover_fill(color(RAISED))
            .child(if refreshing {
                spinner(13.0, GOLD)
            } else {
                glyph(&icons::REFRESH, 14.0, FAINT)
            });
        pill_row = pill_row.child(if refreshing || busy {
            refresh
        } else {
            refresh.on_press(move |s: &mut State| s.refresh_agent_models_for(&owner, true))
        });
    }
    let mut stack = col().grow(1.0).min_w(0.0).gap(6.0).child(pill_row);
    if let Some(error) = state.agent_menu_error.get(&name) {
        stack = stack.child(
            label(
                hub_fill(
                    "gui.agent.model_refresh_failed",
                    "Couldn't refresh the model list: {detail}",
                    &[("detail", error)],
                )
                .as_str(),
                12.0,
                450.0,
                CLAY,
            )
            .key("agent-model-error")
            .wrap_anywhere(),
        );
    }
    let label_key = shared_word("gui.agent.model_label", "Model");
    field_row("agent-field-model", label_key.as_str(), stack)
}

fn agent_effort_field(state: &State, row: &ExtAgentRow) -> El {
    let name = row.name.clone();
    let busy = state.agent_busy.as_deref() == Some(name.as_str());
    let label_key = shared_word("gui.agent.effort_label", "Effort");
    let mut stack = col().grow(1.0).min_w(0.0).gap(5.0);
    if let Some(rungs) = agent_effort_rungs(row) {
        let mut seg = rune::row()
            .key("agent-effort-rungs")
            .role("group")
            .label(label_key.as_str())
            .h(34.0)
            .gap(2.0)
            .padding(2.0)
            .radius(CTL_R)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE));
        for (index, (value, text)) in rungs.into_iter().enumerate() {
            let selected = row.effort.clone().unwrap_or_default() == value;
            let owner = name.clone();
            let set_value = if value.is_empty() {
                None
            } else {
                Some(value.clone())
            };
            let control = rune::row()
                .key(format!("agent-effort-{index}"))
                .role("button")
                .label(text.as_str())
                .checked(selected)
                .focusable(!busy)
                .focus_ring(2.0, -2.0, color(FOCUS_WARM))
                .disabled(busy)
                .grow(1.0)
                .min_w(0.0)
                .h(30.0)
                .px(6.0)
                .center()
                .radius(6.0)
                .fill(if selected {
                    color(SELECTED)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(WASH))
                .child(label(
                    text.as_str(),
                    12.5,
                    if selected { 600.0 } else { 450.0 },
                    if selected { TEXT } else { MUTED },
                ));
            seg = seg.child(if busy {
                control
            } else {
                control.on_press(move |s: &mut State| s.set_agent_effort(&owner, set_value.clone()))
            });
        }
        stack = stack.child(seg);
    } else {
        let mut list = rune::row().w_full().flex_wrap().gap(5.0);
        let mut options: Vec<(String, String)> = vec![(
            String::new(),
            shared_word("gui.agent.effort_default", "The agent's default"),
        )];
        for choice in &row.effort_choices {
            if choice.value.is_empty() {
                continue;
            }
            options.push((
                choice.value.clone(),
                if choice.name.is_empty() {
                    choice.value.clone()
                } else {
                    choice.name.clone()
                },
            ));
        }
        if let Some(effort) = row.effort.as_deref()
            && !effort.is_empty()
            && !row.effort_choices.iter().any(|c| c.value == effort)
        {
            options.push((effort.to_owned(), effort.to_owned()));
        }
        for (index, (value, text)) in options.into_iter().enumerate() {
            let selected = row.effort.clone().unwrap_or_default() == value;
            let owner = name.clone();
            let set_value = if value.is_empty() {
                None
            } else {
                Some(value.clone())
            };
            let control = rune::row()
                .key(format!("agent-effort-{index}"))
                .role("button")
                .label(text.as_str())
                .checked(selected)
                .focusable(!busy)
                .focus_ring(2.0, -2.0, color(FOCUS_WARM))
                .disabled(busy)
                .h(28.0)
                .px(8.0)
                .center()
                .radius(6.0)
                .fill(color(if selected { SELECTED } else { PAPER }))
                .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
                .hover_fill(color(WASH))
                .child(label(text.as_str(), 12.0, 450.0, TEXT));
            list = list.child(if busy {
                control
            } else {
                control.on_press(move |s: &mut State| s.set_agent_effort(&owner, set_value.clone()))
            });
        }
        stack = stack.child(list);
    }
    field_row("agent-field-effort", label_key.as_str(), stack)
}

fn agent_where_field(state: &State, row: &ExtAgentRow) -> Option<El> {
    if row.configured || row.builtin || row.vendored {
        return None;
    }
    let form = state
        .agent_form
        .as_ref()
        .filter(|form| form.name == row.name)?;
    let name = row.name.clone();
    let label_key = shared_word("gui.machine.where", "Runs on");
    let mut chips = rune::row()
        .key("agent-where-chips")
        .w_full()
        .flex_wrap()
        .gap(6.0);
    chips = chips.child(where_chip(
        "agent-where-local",
        shared_word("gui.machine.where_here", "This computer").as_str(),
        form.machine.is_empty(),
        true,
        {
            let owner = name.clone();
            move |s: &mut State| {
                if s.agent_form.as_ref().is_some_and(|f| f.name == owner) {
                    s.set_agent_machine("");
                }
            }
        },
    ));
    if let Some(machines) = &state.machines {
        for machine in machines.iter().filter(|m| m.transport == "ssh") {
            let base = in_parens(&machine.name, &machine.id);
            let text = if machine.node_current {
                base
            } else if machine.node_version.is_some() {
                dashed(
                    &base,
                    &shared_word("gui.machine.needs_update", "Update the node first"),
                )
            } else {
                dashed(
                    &base,
                    &shared_word("gui.machine.needs_node", "Install the node first"),
                )
            };
            let id = machine.id.clone();
            chips = chips.child(where_chip(
                &format!("agent-where-{}", machine.id),
                text.as_str(),
                form.machine == machine.id,
                machine.node_current,
                move |s: &mut State| {
                    if s.agent_form.is_some() {
                        s.set_agent_machine(&id);
                    }
                },
            ));
        }
        if !machines.iter().any(|m| m.transport == "ssh") {
            chips = chips.child(
                label(
                    shared_word(
                        "gui.machine.where_none",
                        "No machine is registered; see the Machines tab.",
                    )
                    .as_str(),
                    11.5,
                    450.0,
                    FAINT,
                )
                .wrap_anywhere(),
            );
        }
    }
    let mut stack = col().grow(1.0).min_w(0.0).gap(6.0).child(chips);
    if !form.machine.is_empty() && row.kind != "openai" {
        let cwd_label = shared_word("gui.machine.remote_cwd", "Working directory on the machine");
        let input = text_input(&form.cwd, TextStyle::new(12.5, 450.0).mono().lh(18.0))
            .key("agent-where-cwd")
            .label(cwd_label)
            .single_line()
            .w_full()
            .h(32.0)
            .px(10.0)
            .radius(CTL_R)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .color(color(TEXT))
            .placeholder("~/raven-work", color(FAINT))
            .on_edit(|s: &mut State| s.agent_cwd_edit());
        stack = stack.child(input);
    }
    Some(field_row("agent-field-where", label_key.as_str(), stack))
}

fn where_chip(
    key: &str,
    text: &str,
    selected: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let control = rune::row()
        .key(key)
        .role("button")
        .label(text)
        .checked(selected)
        .focusable(enabled)
        .disabled(!enabled)
        .h(28.0)
        .px(9.0)
        .center()
        .radius(CTL_R)
        .fill(color(if selected { SELECTED } else { PAPER }))
        .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
        .hover_fill(color(WASH))
        .child(label(
            text,
            12.0,
            if selected { 600.0 } else { 450.0 },
            if enabled { TEXT } else { FAINT },
        ));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn agent_key_field(state: &State, row: &ExtAgentRow) -> El {
    let form = state.agent_form.as_ref();
    let key_label = shared_word("gui.agent.key", "API key");
    let has_key = row.has_api_key;
    let edit = form.map(|form| form.api_key.clone()).unwrap_or_default();
    let input = text_input(&edit, TextStyle::new(12.5, 450.0).mono().lh(18.0))
        .key("agent-api-key")
        .label(key_label.clone())
        .single_line()
        .secure()
        .w_full()
        .h(32.0)
        .px(10.0)
        .radius(CTL_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .placeholder(
            if has_key {
                shared_word("gui.agent.key_set", "Already set")
            } else {
                String::new()
            },
            color(FAINT),
        )
        .on_edit(|s: &mut State| {
            &mut s
                .agent_form
                .as_mut()
                .expect("the agent sheet is open")
                .api_key
        })
        .on_submit(|s: &mut State, _| {
            if let Some(form) = &s.agent_form {
                let name = form.name.clone();
                let key = form.api_key.text.clone();
                if !key.trim().is_empty() {
                    s.save_agent_key(&name, &key);
                }
            }
        });
    field_row("agent-field-key", key_label.as_str(), input)
}

// -- the family picker -----------------------------------------------------

fn family_sheet(state: &State, family: &str, layout: Layout) -> El {
    let width = drawer_width(layout);
    let height = drawer_height(layout);
    let members = state.agent_family_members(family);
    let title = shared_word("gui.agent.fam_mirasim", "Mira");
    let lead = shared_word("gui.agent.fam_lead", "Choose an agent to run through Mira");
    let mut body = col()
        .key("agent-family-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .padding(18.0)
        .pt(14.0)
        .gap(4.0);
    if members.is_empty() {
        body = body.child(label(
            shared_word("gui.agent.none_avail", "Nothing left to connect.").as_str(),
            12.5,
            450.0,
            MUTED,
        ));
    }
    for member in &members {
        let name = member.name.clone();
        let section = crate::app::agent_section(member);
        let missing = section == "missing";
        let stage = crate::app::agent_stage(member);
        let unauthorized = stage == "unauthorized";
        let busy_here = state.agent_busy.as_deref() == Some(name.as_str()) && !missing;
        let testing = agent_testing(state, member);
        let failed = state.agent_failed.get(name.as_str());
        let line = if let Some(failed) = failed {
            let why = failed
                .remedy
                .as_ref()
                .and_then(|remedy| remedy.known_kind())
                .map(agent_why)
                .unwrap_or_default();
            if why.is_empty() {
                agent_refused_label(failed)
            } else {
                dotted(&agent_refused_label(failed), &why)
            }
        } else {
            agent_one_line(member)
        };
        let line_bad = failed.is_some();
        let mut row_item = rune::row()
            .key(format!("agent-family-member-{}", name))
            .w_full()
            .min_h(46.0)
            .padding(7.0)
            .pl(9.0)
            .gap(10.0)
            .center_y();
        row_item = row_item.child(agent_tile(
            state,
            member,
            30.0,
            format!("family-tile-{name}"),
            false,
            true,
        ));
        row_item = row_item.child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(
                    label(name.as_str(), 13.0, 600.0, TEXT)
                        .truncate()
                        .key(format!("agent-family-name-{name}")),
                )
                .child(
                    label(
                        line.as_str(),
                        11.5,
                        450.0,
                        if line_bad { CLAY } else { FAINT },
                    )
                    .truncate()
                    .key(format!("agent-family-line-{name}")),
                ),
        );
        if !missing && !member.model_source.is_empty() {
            let menuless = member.model_source == "fixed"
                || (member.model_source == "agent" && member.model_choices.is_empty());
            let picked = state.agent_picked.get(name.as_str()).cloned();
            let shown_model = picked
                .as_deref()
                .and_then(|value| crate::app::agent_shown_model(state, member, Some(value)));
            let text = if let Some(shown_model) = &shown_model {
                shown_model.id.clone()
            } else if menuless {
                shared_word("gui.agent.model_managed", "Managed by itself")
            } else {
                shared_word("gui.agent.model_own_default", "Its own default")
            };
            let owner = name.clone();
            let pill = rune::row()
                .key(format!("family-model-{name}"))
                .role("button")
                .label(shared_word("gui.agent.model_change", "Change the model").as_str())
                .focusable(!menuless && !busy_here)
                .disabled(menuless || busy_here)
                .w(150.0)
                .h(28.0)
                .px(8.0)
                .gap(5.0)
                .center_y()
                .radius(CTL_R)
                .fill(color(PAPER))
                .border_sides(
                    [1.0; 4],
                    if menuless {
                        Color::TRANSPARENT
                    } else {
                        color(RULE)
                    },
                )
                .child(
                    mono_label(
                        text.as_str(),
                        11.5,
                        600.0,
                        if shown_model.is_some() { TEXT } else { MUTED },
                    )
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate(),
                );
            let pill = if menuless || busy_here {
                pill
            } else {
                pill.on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    let opening = s.agent_family_model.as_deref() != Some(owner.as_str());
                    s.toggle_family_model(&owner);
                    if opening {
                        tx.focus("agent-model-picker-search", true);
                    }
                })
            };
            let mut pill_box = rune::row().shrink().gap(4.0).center_y().child(pill);
            if picked.is_some() {
                let owner = name.clone();
                pill_box = pill_box.child(icon_square(
                    &format!("family-model-clear-{name}"),
                    &icons::CLOSE,
                    shared_word("gui.agent.model_clear", "Back to the default model").as_str(),
                    !busy_here,
                    move |s: &mut State| s.pick_family_model(&owner, None),
                ));
            }
            if member.model_source == "agent" {
                let refreshing = state.agent_menu_pending.contains(&name);
                let owner = name.clone();
                pill_box = pill_box.child(icon_square(
                    &format!("family-model-refresh-{name}"),
                    &icons::REFRESH,
                    shared_word("gui.agent.model_refresh", "Refresh the model list").as_str(),
                    !refreshing && !busy_here,
                    move |s: &mut State| s.refresh_agent_models_for(&owner, true),
                ));
            }
            row_item = row_item.child(pill_box);
        }
        let go_label = if busy_here {
            agent_pending_label(state, member)
        } else if testing {
            shared_word("gui.agent.testing", "Testing")
        } else if missing {
            shared_word("gui.agent.go_install", "Install")
        } else if unauthorized {
            shared_word("gui.agent.unauthorized", "Sign-in needed")
        } else if stage == "stale" {
            shared_word("gui.agent.g_on", "Connected")
        } else {
            shared_word("gui.agent.connect", "Connect")
        };
        let go_enabled = !busy_here && !testing && !unauthorized && stage != "stale";
        let owner = name.clone();
        row_item = row_item.child(mini_button(
            &format!("agent-family-connect-{}", name),
            go_label.as_str(),
            true,
            false,
            go_enabled,
            move |s: &mut State| {
                if missing {
                    s.open_agent(&owner);
                } else {
                    s.connect_agent_member(&owner);
                }
            },
        ));
        body = body.child(row_item);
    }
    body = body.scroll_bar_styled(overlay_bar());
    let header = rune::row()
        .w_full()
        .center_y()
        .gap(12.0)
        .padding(20.0)
        .pb(0.0)
        .pr(16.0)
        .child(mark_plate(
            state,
            "mirasim",
            46.0,
            "family-head-tile".into(),
            29.0,
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(mono_label(title.as_str(), 16.0, 600.0, TEXT))
                .child(label(lead.as_str(), 12.0, 450.0, FAINT)),
        )
        .child(icon_square(
            "agent-family-close",
            &icons::CLOSE,
            shared_word("gui.close", "Close").as_str(),
            true,
            State::close_family_sheet,
        ));
    col()
        .key("agent-family-detail")
        .role("dialog")
        .label(title.as_str())
        .modal(true, State::close_family_sheet)
        .w(width)
        .h(height)
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(PANEL))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .child(header)
        .child(body)
}

// -- the agent model picker ------------------------------------------------

#[derive(Clone)]
struct AgentPickerLabel {
    label: String,
    context_window: Option<u64>,
}

#[derive(Clone)]
struct AgentPickerProvider {
    id: String,
    name: String,
    models: Vec<String>,
    labels: std::collections::BTreeMap<String, AgentPickerLabel>,
}

#[derive(Clone)]
enum AgentPickerTarget {
    Sheet(String),
    Family(String),
}

struct AgentPickerView {
    target: AgentPickerTarget,
    providers: Vec<AgentPickerProvider>,
    current: Option<(String, String)>,
    empty_key: (&'static str, &'static str),
    send_provider: bool,
    anchor_key: String,
    dialog_key: &'static str,
}

impl AgentPickerView {
    fn shown_providers(&self, query: &str) -> Vec<&AgentPickerProvider> {
        if !query.is_empty() {
            let hits: Vec<_> = self
                .providers
                .iter()
                .filter(|p| {
                    p.models
                        .iter()
                        .any(|model| model.to_lowercase().contains(query))
                })
                .collect();
            if !hits.is_empty() {
                return hits;
            }
        }
        self.providers.iter().collect()
    }

    fn selection<'a>(
        &self,
        shown: &[&'a AgentPickerProvider],
        choice: Option<&str>,
    ) -> Option<&'a AgentPickerProvider> {
        let wanted = choice.or_else(|| self.current.as_ref().map(|(_, id)| id.as_str()));
        shown
            .iter()
            .copied()
            .find(|p| Some(p.id.as_str()) == wanted)
            .or_else(|| shown.first().copied())
    }
}

fn agent_picker_view(state: &State) -> Option<AgentPickerView> {
    if state.agent_model_open {
        let name = state.agent_selected.clone()?;
        let row = state.agent_row(&name)?;
        if crate::app::agent_model_menuless(state, row) {
            return None;
        }
        let value = state.agent_model(row).unwrap_or("").to_owned();
        let shown = (row.model_source != "fixed")
            .then(|| {
                crate::app::agent_shown_model(
                    state,
                    row,
                    (!value.is_empty()).then_some(value.as_str()),
                )
            })
            .flatten();
        let current = shown.as_ref().map(|shown| {
            let model = if row.model_source == "agent" {
                value.clone()
            } else {
                shown.id.clone()
            };
            (model, shown.provider.clone())
        });
        let providers = agent_picker_providers(state, row, current.as_ref());
        let empty_key = if row.model_source == "raven" {
            ("gui.agent.model_no_provider", "Connect a provider first")
        } else {
            ("gui.agent.model_managed", "Managed by itself")
        };
        return Some(AgentPickerView {
            target: AgentPickerTarget::Sheet(name),
            providers,
            current,
            empty_key,
            send_provider: row.model_source == "raven",
            anchor_key: "agent-field-model".into(),
            dialog_key: "agent-detail",
        });
    }
    let name = state.agent_family_model.clone()?;
    let family = state.agent_family_selected.as_deref()?;
    let row = state.agent_row(&name)?;
    if agent_family_of(row) != Some(family)
        || crate::app::agent_section(row) == "missing"
        || crate::app::agent_model_menuless(state, row)
    {
        return None;
    }
    let pick = state.agent_picked.get(&name).cloned().unwrap_or_default();
    let shown = (!pick.is_empty())
        .then(|| crate::app::agent_shown_model(state, row, Some(pick.as_str())))
        .flatten();
    let current = shown
        .as_ref()
        .map(|shown| (pick.clone(), shown.provider.clone()));
    let providers = agent_picker_providers(state, row, current.as_ref());
    Some(AgentPickerView {
        target: AgentPickerTarget::Family(name.clone()),
        providers,
        current,
        empty_key: ("gui.agent.model_managed", "Managed by itself"),
        send_provider: false,
        anchor_key: format!("agent-family-member-{name}"),
        dialog_key: "agent-family-detail",
    })
}

fn agent_picker_providers(
    state: &State,
    row: &ExtAgentRow,
    current: Option<&(String, String)>,
) -> Vec<AgentPickerProvider> {
    if row.model_source == "raven" {
        return crate::app::role_providers(state, "chat")
            .into_iter()
            .map(|provider| {
                let held = current
                    .filter(|(_, provider_id)| provider_id == &provider.slug)
                    .map(|(model, _)| model.as_str());
                let models = crate::app::role_offered_models(provider, "text", held);
                let labels = provider
                    .model_labels
                    .iter()
                    .map(|(model, facts)| {
                        (
                            model.clone(),
                            AgentPickerLabel {
                                label: facts.label.trim().to_owned(),
                                context_window: facts.context_window,
                            },
                        )
                    })
                    .collect();
                AgentPickerProvider {
                    id: provider.slug.clone(),
                    name: provider.name.clone(),
                    models,
                    labels,
                }
            })
            .collect();
    }
    if row.model_source != "agent" {
        return Vec::new();
    }
    let mut order: Vec<String> = Vec::new();
    let mut groups: std::collections::BTreeMap<String, AgentPickerProvider> =
        std::collections::BTreeMap::new();
    for choice in &row.model_choices {
        let id = if choice.group.is_empty() {
            row.name.clone()
        } else {
            choice.group.clone()
        };
        if !groups.contains_key(&id) {
            order.push(id.clone());
            groups.insert(
                id.clone(),
                AgentPickerProvider {
                    id: id.clone(),
                    name: id.clone(),
                    models: Vec::new(),
                    labels: std::collections::BTreeMap::new(),
                },
            );
        }
        if let Some(group) = groups.get_mut(&id) {
            group.models.push(choice.value.clone());
            if !choice.name.is_empty() {
                group.labels.insert(
                    choice.value.clone(),
                    AgentPickerLabel {
                        label: choice.name.clone(),
                        context_window: None,
                    },
                );
            }
        }
    }
    order
        .into_iter()
        .filter_map(|id| groups.remove(&id))
        .collect()
}

fn commit_agent_picker(
    state: &mut State,
    target: &AgentPickerTarget,
    model: &str,
    provider: Option<String>,
) {
    match target {
        AgentPickerTarget::Sheet(name) => {
            state.pick_agent_model(name, Some(model.to_owned()), provider);
            state.close_agent_model_picker();
        }
        AgentPickerTarget::Family(name) => {
            state.pick_family_model(name, Some(model.to_owned()));
            state.close_family_model_picker();
        }
    }
}

fn close_agent_picker(state: &mut State, target: &AgentPickerTarget) {
    match target {
        AgentPickerTarget::Sheet(_) => state.close_agent_model_picker(),
        AgentPickerTarget::Family(_) => state.close_family_model_picker(),
    }
}

fn picker_empty(note: String) -> El {
    el().key("agent-model-empty")
        .w_full()
        .px(14.0)
        .py(18.0)
        .center()
        .transition(Transition::none())
        .child(plain(note, 12.5, 450.0, FAINT))
}

fn agent_picker_placement(
    anchor: Option<[f32; 4]>,
    bounds: [f32; 4],
    vw: f32,
    vh: f32,
) -> (f32, f32, bool) {
    const TALL: f32 = 400.0;
    const SHALLOW: f32 = 0.65;
    if let Some([ax, ay, _, ah]) = anchor {
        let bottom = ay + ah;
        let w = (bounds[2] - 20.0 - ax).max(320.0).min(560.0);
        let below = vh - bottom - 14.0;
        let above = ay - 14.0;
        let down = below >= TALL * SHALLOW || below >= above;
        let h = (if down { below } else { above }).max(160.0).min(TALL);
        return (w, h, !down);
    }
    let w = 320.0_f32.min((vw - 16.0).max(160.0));
    let h = TALL.min((vh - 24.0).max(160.0));
    let _ = bounds;
    (w, h, false)
}

pub(super) fn hub_overlays(state: &State, layout: Layout, cx: &Cx<State>) -> Vec<El> {
    let Some(view) = agent_picker_view(state) else {
        return Vec::new();
    };
    let bounds = match cx.window_layout(view.dialog_key) {
        Some(rect) => [rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3]],
        None => [0.0, 0.0, layout.width, layout.height],
    };
    let anchor = cx
        .window_layout(&view.anchor_key)
        .or_else(|| cx.layout(&view.anchor_key));
    let (w, h, above) = agent_picker_placement(anchor, bounds, layout.width, layout.height);
    let backdrop_target = view.target.clone();
    let panel = agent_model_picker_panel(state, &view, layout.width, w, h, above);
    vec![
        el().key("agent-model-picker-backdrop")
            .w_full()
            .h_full()
            .anchored_backdrop(view.dialog_key)
            .on_press(move |s: &mut State| close_agent_picker(s, &backdrop_target)),
        panel,
    ]
}

fn agent_model_picker_panel(
    state: &State,
    view: &AgentPickerView,
    vw: f32,
    w: f32,
    h: f32,
    above: bool,
) -> El {
    let title = shared_word("gui.agent.model_label", "Model");
    let placeholder = shared_word("gui.model.pick_search", "Search or type a model ID");
    let raw_query = state.agent_model_query.text.trim().to_owned();
    let ql = raw_query.to_lowercase();
    let hits_for = |provider: &AgentPickerProvider| -> Vec<String> {
        if ql.is_empty() {
            provider.models.clone()
        } else {
            provider
                .models
                .iter()
                .filter(|model| model.to_lowercase().contains(&ql))
                .cloned()
                .collect()
        }
    };
    let shown_providers = view.shown_providers(&ql);
    let current_provider = view
        .current
        .as_ref()
        .map(|(_, id)| id.as_str())
        .unwrap_or("");
    let selected = view.selection(&shown_providers, state.agent_model_provider.as_deref());
    let selected_id = selected.map(|provider| provider.id.as_str()).unwrap_or("");
    let rows = selected.as_ref().map(|p| hits_for(p)).unwrap_or_default();

    let submit_target = view.target.clone();
    let submit_model = rows.first().cloned();
    let submit_provider = if view.send_provider {
        selected.as_ref().map(|provider| provider.id.clone())
    } else {
        None
    };
    let submit_enabled = selected.is_some() && submit_model.is_some();
    let search = text_input(
        &state.agent_model_query,
        TextStyle::new(14.0, 450.0).lh(21.0),
    )
    .key("agent-model-picker-search")
    .label(placeholder.clone())
    .grow(1.0)
    .min_w(0.0)
    .h(21.0)
    .color(color(TEXT))
    .placeholder(placeholder, color(FAINT))
    .on_edit(|s: &mut State| &mut s.agent_model_query)
    .on_input_change(|state: &mut State, _| {
        let query = state.agent_model_query.text.trim().to_lowercase();
        if !query.is_empty()
            && let Some(view) = agent_picker_view(state)
        {
            let shown = view.shown_providers(&query);
            if let Some(provider) = view.selection(&shown, state.agent_model_provider.as_deref()) {
                state.agent_model_provider = Some(provider.id.clone());
            }
        }
    })
    .on_submit(move |s: &mut State, _tx: &mut rune::Tx| {
        if submit_enabled && let Some(model) = submit_model.as_ref() {
            commit_agent_picker(s, &submit_target, model, submit_provider.clone());
        }
    });
    let head = row()
        .w_full()
        .center_y()
        .gap(10.0)
        .px(14.0)
        .py(10.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE))
        .child(plain(title.clone(), 13.5, 600.0, TEXT).shrink())
        .child(glyph(&icons::SEARCH, 15.0, FAINT).ml(6.0))
        .child(search);

    let left_width = if vw <= 560.0 { 140.0 } else { 200.0 };
    let mut left = col()
        .key("agent-model-providers")
        .w(left_width)
        .h_full()
        .min_h(0.0)
        .gap(0.0)
        .padding(8.0)
        .border_sides([0.0, 1.0, 0.0, 0.0], color(LINE))
        .scroll(ScrollSpec::default());
    for provider in &shown_providers {
        let id = provider.id.clone();
        let selected_provider = selected_id == id;
        let hits = hits_for(provider).len().to_string();
        let mut button = row()
            .key(format!("agent-model-provider-{id}"))
            .role("button")
            .label(provider.name.clone())
            .help(provider.name.clone())
            .focusable(true)
            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
            .w_full()
            .py(7.0)
            .px(10.0)
            .gap(8.0)
            .center_y()
            .radius(8.0)
            .transition(Transition::none())
            .fill(if selected_provider {
                color(RAISED)
            } else {
                Color::TRANSPARENT
            });
        if selected_provider {
            button = button.current(rune::Current::True);
        } else {
            button = button.hover_fill(color(SURFACE));
        }
        let press_id = id.clone();
        button = button
            .child(provider_mark(state, &provider.name, &id, 20.0))
            .child(
                plain(
                    provider.name.clone(),
                    13.5,
                    if selected_provider { 600.0 } else { 450.0 },
                    TEXT,
                )
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
            )
            .child(plain(hits, 12.5, 450.0, FAINT));
        if current_provider == id {
            button = button.child(
                el().key(format!("agent-model-provider-dot-{id}"))
                    .size(5.0, 5.0)
                    .radius(2.5)
                    .fill(color(GOLD)),
            );
        }
        left = left.child(button.on_press(move |s: &mut State| {
            s.agent_model_provider = Some(press_id.clone());
        }));
    }
    left = left.scroll_bar_styled(overlay_bar());

    let mut right = col()
        .key("agent-model-list")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .min_h(0.0)
        .gap(0.0)
        .padding(8.0)
        .pb(12.0)
        .scroll(ScrollSpec::default());
    if selected.is_none() {
        let note = shared_word(view.empty_key.0, view.empty_key.1);
        right = right.child(picker_empty(note));
    } else if rows.is_empty() {
        let note = shared_word("gui.model.pick_none", "No models added here yet");
        right = right.child(picker_empty(note));
    } else if let Some(provider) = selected.as_ref() {
        for model in &rows {
            let facts = provider.labels.get(model);
            let display = facts
                .map(|facts| facts.label.as_str())
                .filter(|label| !label.is_empty())
                .unwrap_or(model.as_str())
                .to_owned();
            let on = view
                .current
                .as_ref()
                .is_some_and(|(current_model, current_provider)| {
                    current_model == model && current_provider == &provider.id
                });
            let win = facts
                .and_then(|facts| facts.context_window)
                .filter(|w| *w > 0);
            let key = if view.send_provider {
                format!("agent-model-{}-{model}", provider.id)
            } else {
                format!("agent-model-{model}")
            };
            let target = view.target.clone();
            let picked_model = model.clone();
            let provider_arg = if view.send_provider {
                Some(provider.id.clone())
            } else {
                None
            };
            let mut item = row()
                .key(key)
                .role("button")
                .label(display.clone())
                .focusable(true)
                .focus_ring(2.0, -2.0, color(FOCUS_WARM))
                .w_full()
                .py(7.0)
                .px(10.0)
                .gap(10.0)
                .center_y()
                .radius(8.0)
                .transition(Transition::none())
                .hover_fill(color(SURFACE))
                .child(
                    plain(display, 13.0, 450.0, TEXT)
                        .font(TextStyle::new(13.0, 450.0).mono().lh(19.5))
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                );
            if on {
                item = item.child(plain("\u{2713}", 14.0, 450.0, WARM));
            }
            if let Some(win) = win {
                let mut win_el = plain(format!("{}k", win / 1000), 11.5, 450.0, FAINT);
                if on {
                    win_el = win_el.ml(8.0);
                }
                item = item.child(win_el);
            }
            right = right.child(item.on_press(move |s: &mut State| {
                commit_agent_picker(s, &target, &picked_model, provider_arg.clone());
            }));
        }
    }
    right = right.scroll_bar_styled(overlay_bar());

    let escape_target = view.target.clone();
    let mut panel = col()
        .key("agent-model-picker")
        .role("dialog")
        .label(title)
        .on_escape(move |s: &mut State, _| close_agent_picker(s, &escape_target))
        .focus_return(view.anchor_key.as_str())
        .anchored(
            view.anchor_key.as_str(),
            if above {
                rune::Side::Top
            } else {
                rune::Side::Bottom
            },
            rune::Align::Start,
            6.0,
        )
        .anchored_flip(false)
        .w(w)
        .h(h)
        .radius(12.0)
        .clip_rounded(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(LINE))
        .box_shadows_slice(&floating(light_mode()))
        .child(head)
        .child(
            row()
                .key("agent-model-picker-body")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .child(left)
                .child(right),
        );
    if motion_allowed() {
        let origin = rune::Vec2::new(0.0, if above { 1.0 } else { 0.0 });
        let enter = Transition::scale_anchor(0.94, origin)
            .combined(Transition::offset(0.0, if above { 6.0 } else { -6.0 }))
            .combined(Transition::opacity());
        panel = panel
            .transition(Transition::asymmetric(enter, enter))
            .transition_motion(
                Curve::tween(0.36, Easing::cubic(0.2, 1.45, 0.35, 1.0)),
                Curve::tween(0.15, Easing::EASE_IN),
            )
            .transition_opacity_motion(
                Curve::tween(0.17, Easing::EASE),
                Curve::tween(0.15, Easing::EASE_IN),
            );
    } else {
        panel = panel.transition(Transition::none());
    }
    panel
}

// -- channels --------------------------------------------------------------

fn channel_name(row: &ChannelRow) -> String {
    shared_word(
        &format!("gui.chan.{}", row.name),
        channel_label(&row.name).as_str(),
    )
}

fn channel_read_failed(row: &ChannelRow) -> bool {
    row.error.is_some()
}

fn channel_is_configured(row: &ChannelRow) -> bool {
    !channel_read_failed(row)
        && if row.fields.is_empty() {
            true
        } else {
            row.missing.is_empty()
        }
}

fn channel_state_line(row: &ChannelRow, host_up: bool) -> (&'static str, String) {
    if channel_read_failed(row) {
        let why = row.error.clone().unwrap_or_default();
        if why.is_empty() {
            return (
                "bad",
                shared_word(
                    "gui.conn.st_read_failed",
                    "Couldn't read the channel's fields",
                ),
            );
        }
        return (
            "bad",
            hub_fill(
                "gui.conn.st_read_failed_why",
                "Couldn't read the channel's fields: {why}",
                &[("why", &why)],
            ),
        );
    }
    match channel_shown(row, host_up) {
        ChannelShown::Live => return ("ok", shared_word("gui.conn.st_live", "Receiving")),
        ChannelShown::Broken => {
            if let Some(why) = row.cannot_start_reason.clone().filter(|w| !w.is_empty()) {
                return (
                    "bad",
                    hub_fill(
                        "gui.conn.st_bad_why",
                        "Couldn't connect: {why}",
                        &[("why", &why)],
                    ),
                );
            }
            return ("bad", shared_word("gui.conn.st_bad", "Couldn't connect"));
        }
        ChannelShown::Idle => {}
    }
    let missing = row.missing.len();
    if missing > 0 {
        return (
            "off",
            hub_fill(
                "gui.conn.st_missing",
                "{n} credentials still needed",
                &[("n", &missing.to_string())],
            ),
        );
    }
    if channel_is_configured(row) {
        ("off", shared_word("gui.conn.st_off", "Switched off"))
    } else {
        ("off", String::new())
    }
}

fn channel_line_text(row: &ChannelRow, host_up: bool) -> String {
    if channel_read_failed(row) {
        return shared_word(
            "gui.conn.line_read_failed",
            "Couldn't read this channel's fields",
        );
    }
    match channel_shown(row, host_up) {
        ChannelShown::Live => {
            return shared_word("gui.conn.line_live", "Messages you send there reach Raven");
        }
        ChannelShown::Broken => {
            if row.cannot_start {
                return shared_word(
                    "gui.conn.line_cannot_start",
                    "A dependency is missing, so it can't start. Open for the fix.",
                );
            }
            return shared_word(
                if channel_scan_login(row) {
                    "gui.conn.line_bad_scan"
                } else {
                    "gui.conn.line_bad_creds"
                },
                if channel_scan_login(row) {
                    "Sign-in didn't finish. Open to scan again."
                } else {
                    "Credentials may be wrong. Open to update them."
                },
            );
        }
        ChannelShown::Idle => {}
    }
    if channel_scan_login(row) {
        return shared_word(
            "gui.conn.line_scan",
            "Sign in by scanning a code with your phone",
        );
    }
    let missing = row.missing.len();
    if missing > 0 {
        return hub_fill(
            "gui.conn.line_creds",
            "Needs keys from its developer console",
            &[("n", &missing.to_string())],
        );
    }
    shared_word(
        if row.enabled {
            "gui.conn.line_saved"
        } else {
            "gui.conn.line_ready"
        },
        if row.enabled {
            "Credentials saved"
        } else {
            "Credentials saved, not switched on"
        },
    )
}

fn channel_dot(shown: ChannelShown, size: f32) -> El {
    match shown {
        ChannelShown::Live => el().size(size, size).radius(size / 2.0).fill(color(GREEN)),
        ChannelShown::Broken => el().size(size, size).radius(size / 2.0).fill(color(CLAY)),
        ChannelShown::Idle => el().size(0.0, 0.0),
    }
}

fn channel_tab_bar(state: &State, scanning: bool) -> El {
    let counts = state.channel_counts();
    let tabs = [
        (
            ChannelTab::All,
            "channel-tab-all",
            "gui.conn.tab_all",
            "All",
            counts.all,
        ),
        (
            ChannelTab::On,
            "channel-tab-on",
            "gui.conn.tab_on",
            "Connected",
            counts.on,
        ),
        (
            ChannelTab::Off,
            "channel-tab-off",
            "gui.conn.tab_off",
            "Not connected",
            counts.off,
        ),
    ];
    let mut bar = rune::row()
        .key("channel-tabs")
        .role("tablist")
        .w_full()
        .gap(4.0)
        .mb(16.0);
    for (tab, key, label_key, fallback, count) in tabs {
        let title = shared_word(label_key, fallback);
        let selected = state.channel_tab == tab;
        let mut control = rune::row()
            .key(key)
            .role("tab")
            .label(in_parens(&title, &count.to_string()))
            .checked(selected)
            .focusable(true)
            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
            .h(30.0)
            .px(12.0)
            .gap(5.0)
            .center()
            .radius(8.0)
            .fill(if selected {
                color(RAISED)
            } else {
                Color::TRANSPARENT
            })
            .hover_fill(color(WASH))
            .child(label(
                title.as_str(),
                13.0,
                if selected { 550.0 } else { 450.0 },
                if selected { TEXT } else { MUTED },
            ));
        if scanning {
            control = control.child(el().w(14.0).h(10.0).radius(3.0).fill(color(RAISED)));
        } else {
            control = control.child(label(
                crate::i18n::fill("({count})", &[("count", &count.to_string())]).as_str(),
                11.5,
                450.0,
                FAINT,
            ));
        }
        bar = bar.child(control.on_press(move |s: &mut State| s.set_channel_tab(tab)));
    }
    bar
}

fn channels_module(state: &State, width: f32) -> El {
    let cols = hub_columns(width);
    let scanning = state.channels.is_none();
    let mut body = col()
        .key("channels-module")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0);
    if let Some(error) = &state.error {
        body = body.child(
            label(error.as_str(), 12.5, 500.0, ERROR)
                .wrap_anywhere()
                .mb(8.0),
        );
    }
    body = body.child(channel_tab_bar(state, scanning));
    if state.channels.is_some() && !state.channels_gateway {
        body = body.child(
            rune::row()
                .key("channel-host-notice")
                .role("status")
                .w_full()
                .gap(9.0)
                .center_y()
                .px(13.0)
                .py(9.0)
                .radius(9.0)
                .fill(color(GOLD).alpha(0.09))
                .mb(14.0)
                .child(el().size(6.0, 6.0).radius(3.0).fill(color(GOLD)))
                .child(
                    label(
                        shared_word(
                            "gui.conn.host_down",
                            "Raven isn't running in the background, so channels can't receive messages right now.",
                        )
                        .as_str(),
                        12.5,
                        450.0,
                        TEXT,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    if let Some(status) = &state.channels_status
        && state.channel_selected.is_none()
    {
        body = body.child(
            label(status.as_str(), 12.0, 500.0, CLAY)
                .key("channel-status")
                .wrap_anywhere()
                .mb(8.0),
        );
    }
    if scanning {
        body = body.child(wait_grid(cols, 12));
        return body;
    }
    let visible = state.visible_channels();
    if visible.is_empty() {
        let (key, fallback) = match state.channel_tab {
            ChannelTab::All => ("gui.conn.none", "No channels available yet"),
            ChannelTab::On => ("gui.conn.none_on", "No channel connected yet"),
            ChannelTab::Off => ("gui.conn.none_off", "Every channel is connected"),
        };
        return body.child(panel_entrance(
            label(shared_word(key, fallback).as_str(), 13.0, 450.0, FAINT)
                .key("channels-empty")
                .wrap_anywhere()
                .py(18.0)
                .px(16.0),
        ));
    }
    let mut grid = el()
        .key("channels-grid")
        .w_full()
        .gap(HUB_CARD_GAP)
        .grid_columns(&hub_grid_tracks(cols))
        .pb(24.0);
    for channel in visible {
        grid = grid.child(channel_card(state, channel));
    }
    let scroll = col()
        .key("channels-grid-scroll")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .child(panel_entrance(grid));
    body.child(scroll.scroll_bar_styled(overlay_bar()))
}

fn channel_card(state: &State, channel: &ChannelRow) -> El {
    let name = channel.name.clone();
    let title = channel_name(channel);
    let shown = channel_shown(channel, state.channels_gateway);
    let current = state.channel_selected.as_deref() == Some(name.as_str());
    let live = shown == ChannelShown::Live;
    let mut top = rune::row()
        .w_full()
        .center_y()
        .gap(10.0)
        .min_h(32.0)
        .child(channel_mark_visual(
            state,
            &name,
            32.0,
            format!("channel-mark-{name}"),
        ))
        .child(
            rune::row()
                .grow(1.0)
                .min_w(0.0)
                .center_y()
                .gap(7.0)
                .child(label(title.as_str(), 14.0, 600.0, TEXT).truncate())
                .child(match shown {
                    ChannelShown::Live | ChannelShown::Broken => channel_dot(shown, 6.0),
                    ChannelShown::Idle => el().size(0.0, 0.0),
                }),
        );
    if !live {
        let open_name = name.clone();
        top = top.child(icon_square(
            &format!("channel-connect-{name}"),
            &icons::PLUS,
            shared_word("gui.conn.connect", "Connect").as_str(),
            true,
            move |s: &mut State| s.open_channel_sheet(&open_name),
        ));
    }
    let (foot_bad, foot_text) = match shown {
        ChannelShown::Live => ("quiet", shared_word("gui.conn.foot_on", "Connected")),
        ChannelShown::Broken => (
            "bad",
            shared_word("gui.conn.foot_bad", "Connection problem"),
        ),
        ChannelShown::Idle => ("quiet", shared_word("gui.conn.foot_off", "Not connected")),
    };
    let foot = if foot_bad == "bad" {
        rune::row()
            .key(format!("channel-foot-{name}"))
            .w_full()
            .h(30.0)
            .px(9.0)
            .center_y()
            .radius(7.0)
            .fill(color(CLAY).alpha(0.06))
            .child(label(foot_text.as_str(), 12.0, 600.0, CLAY).truncate())
    } else {
        rune::row()
            .key(format!("channel-foot-{name}"))
            .w_full()
            .h(30.0)
            .center_y()
            .child(label(foot_text.as_str(), 12.0, 450.0, FAINT).truncate())
    };
    let open_name = name.clone();
    col()
        .key(format!("channel-card-{name}"))
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .w_full()
        .min_h(104.0)
        .padding(14.0)
        .gap(0.0)
        .radius(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(if current { FOCUS_WARM } else { RULE }))
        .child(top)
        .child(
            label(
                channel_line_text(channel, state.channels_gateway).as_str(),
                12.0,
                450.0,
                MUTED,
            )
            .wrap_anywhere()
            .max_lines(2)
            .py(10.0)
            .min_h(36.0),
        )
        .child(foot)
        .on_press(move |s: &mut State| s.open_channel_sheet(&open_name))
}

fn channel_field_view(edit: &ChannelEdit) -> El {
    let key = edit.key.clone();
    let say = crate::i18n::shared(&format!("gui.connf.{key}")).unwrap_or_else(|| {
        if !edit.label.is_empty() && edit.label != key {
            edit.label.clone()
        } else {
            key.clone()
        }
    });
    let prose = say.chars().count() > 44;
    let shown_label = if prose { edit.key.clone() } else { say.clone() };
    let edit_key = key.clone();
    let mut input = text_input(&edit.value, TextStyle::new(13.0, 450.0).lh(19.0))
        .key(format!("channel-field-{key}"))
        .label(if prose {
            say.clone()
        } else {
            edit.label.clone()
        })
        .single_line()
        .w_full()
        .h(36.0)
        .px(10.0)
        .radius(CTL_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .placeholder(
            if edit.stored {
                shared_word("gui.conn.field_set", "Saved")
            } else {
                String::new()
            },
            color(FAINT),
        )
        .on_edit(move |s: &mut State| s.channel_field(&edit_key));
    if edit.secret {
        input = input.secure();
    }
    col()
        .key(format!("channel-field-box-{key}"))
        .w_full()
        .gap(6.0)
        .child(
            label(shown_label.as_str(), 12.0, 450.0, MUTED)
                .help(say.clone())
                .key(format!("channel-field-label-{key}")),
        )
        .child(input)
}

fn channel_fields_group<'a>(
    name: &str,
    edits: &[&'a ChannelEdit],
) -> Vec<(Option<String>, Vec<&'a ChannelEdit>)> {
    if name != "email" {
        return vec![(None, edits.to_vec())];
    }
    let table = [
        ("imap_", shared_word("gui.conn.g_imap", "Receiving (IMAP)")),
        ("smtp_", shared_word("gui.conn.g_smtp", "Sending (SMTP)")),
    ];
    let rest: Vec<&ChannelEdit> = edits
        .iter()
        .copied()
        .filter(|edit| !table.iter().any(|(prefix, _)| edit.key.starts_with(prefix)))
        .collect();
    let mut out: Vec<(Option<String>, Vec<&ChannelEdit>)> = Vec::new();
    if !rest.is_empty() {
        out.push((None, rest));
    }
    for (prefix, title) in table {
        let hit: Vec<&ChannelEdit> = edits
            .iter()
            .copied()
            .filter(|edit| edit.key.starts_with(prefix))
            .collect();
        if !hit.is_empty() {
            out.push((Some(title.clone()), hit));
        }
    }
    out
}

fn channel_sheet(state: &State, channel: &ChannelRow, layout: Layout) -> El {
    let width = drawer_width(layout);
    let height = drawer_height(layout);
    let name = channel.name.clone();
    let title = channel_name(channel);
    let host_up = state.channels_gateway;
    let shown = channel_shown(channel, host_up);
    let signing = crate::app::channel_scan_login(channel)
        && channel_conn_state(channel) != ChannelConnState::Live;
    let (state_cls, state_text) = channel_state_line(channel, host_up);
    let state_text = if signing && shown != ChannelShown::Broken {
        shared_word(
            "gui.conn.cost_scan_line",
            "Signs in by scanning a code on your phone.",
        )
    } else {
        state_text
    };
    let state_ink = match state_cls {
        "ok" => GREEN,
        "bad" => CLAY,
        _ => FAINT,
    };
    let header = rune::row()
        .w_full()
        .center_y()
        .gap(12.0)
        .padding(20.0)
        .pb(0.0)
        .pr(16.0)
        .child(channel_mark_visual(
            state,
            &name,
            46.0,
            format!("channel-sheet-mark-{name}"),
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(mono_label(title.as_str(), 16.0, 600.0, TEXT).truncate())
                .child(
                    rune::row()
                        .gap(6.0)
                        .center_y()
                        .child(match shown {
                            ChannelShown::Live | ChannelShown::Broken => channel_dot(shown, 5.0),
                            ChannelShown::Idle => el().size(0.0, 0.0),
                        })
                        .child(label(state_text.as_str(), 11.5, 450.0, state_ink)),
                ),
        )
        .child(icon_square(
            "channel-sheet-close",
            &icons::CLOSE,
            shared_word("gui.conn.close", "Close").as_str(),
            true,
            State::close_channel_sheet,
        ));
    let body = if signing {
        channel_scan_body(state, channel, &name)
    } else {
        channel_form_body(state, channel, &name)
    };
    col()
        .key("channel-sheet")
        .role("dialog")
        .label(title.as_str())
        .modal(true, State::close_channel_sheet)
        .w(width)
        .h(height)
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(PANEL))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .child(header)
        .child(body)
}

fn channel_scan_body(state: &State, channel: &ChannelRow, name: &str) -> El {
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
    let stalled = !up && (channel.enabled || !state.channels_gateway);
    let mut qr_col = col()
        .w(172.0)
        .shrink()
        .center()
        .gap(10.0)
        .child(channel_qr_code(state, phase, image));
    if phase == ChannelQrPhase::Down && state.channels_gateway {
        let owner = name.to_owned();
        qr_col = qr_col.child(mini_button(
            &format!("channel-qr-retry-panel-{name}"),
            shared_word("gui.conn.w_retry", "Try again").as_str(),
            true,
            false,
            !state.channels_busy,
            move |s: &mut State| s.start_channel(&owner),
        ));
    }
    let mut steps = col().grow(1.0).min_w(0.0).gap(10.0);
    steps = steps.child(channel_qr_step(
        "1",
        channel.enabled,
        !channel.enabled,
        &shared_word(
            if channel.enabled {
                "gui.conn.w1_done"
            } else {
                "gui.conn.w1_idle"
            },
            if channel.enabled {
                "Started"
            } else {
                "Press Connect"
            },
        ),
        None,
    ));
    let step2_sub = if !up && stalled {
        Some(if state.channels_gateway {
            shared_word(
                "gui.conn.w2_down",
                "The code expired. Try again for a new one.",
            )
        } else {
            shared_word(
                "gui.conn.w2_blocked",
                "Raven isn't running in the background. The code appears once it is.",
            )
        })
    } else {
        None
    };
    steps = steps.child(channel_qr_step(
        "2",
        paired,
        up && !paired,
        &shared_word(
            if paired {
                "gui.conn.w2_done"
            } else {
                "gui.conn.w2"
            },
            if paired {
                "Scanned"
            } else {
                "Scan with your phone"
            },
        ),
        step2_sub.as_deref(),
    ));
    steps = steps.child(channel_qr_step(
        "3",
        false,
        paired,
        &shared_word("gui.conn.w3", "Start receiving"),
        None,
    ));
    let mut status = col()
        .key("channel-qr-panel")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0);
    if let Some(message) = &state.channels_status {
        status = status.child(
            label(message.as_str(), 12.0, 500.0, CLAY)
                .key("channel-status")
                .wrap_anywhere()
                .pb(8.0),
        );
    }
    let body = rune::row()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .padding(18.0)
        .pt(14.0)
        .gap(24.0)
        .child(qr_col)
        .child(col().grow(1.0).min_w(0.0).child(steps));
    status = status.child(body);
    let mut foot = rune::row()
        .key("channel-qr-foot")
        .w_full()
        .gap(9.0)
        .center_y()
        .padding(14.0)
        .pl(20.0)
        .pr(20.0)
        .pb(18.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    if channel.enabled && !paired {
        let owner = name.to_owned();
        foot = foot.child(text_button(
            &format!("channel-qr-disconnect-{name}"),
            shared_word("gui.conn.disconnect", "Disconnect").as_str(),
            !state.channels_busy,
            move |s: &mut State| s.toggle_channel(&owner),
        ));
    }
    foot = foot.child(
        label(
            if up && !paired {
                shared_word(
                    "gui.conn.w_wait",
                    "Waiting for the scan. Closing this won't stop it.",
                )
            } else {
                String::new()
            }
            .as_str(),
            11.5,
            450.0,
            FAINT,
        )
        .grow(1.0)
        .min_w(0.0)
        .truncate(),
    );
    let owner = name.to_owned();
    if !channel.enabled {
        foot = foot.child(mini_button(
            &format!("channel-qr-connect-{name}"),
            shared_word("gui.conn.connect", "Connect").as_str(),
            true,
            false,
            !state.channels_busy,
            move |s: &mut State| s.start_channel(&owner),
        ));
    } else if paired {
        foot = foot.child(mini_button(
            "channel-qr-done",
            shared_word("gui.conn.w_done", "Done").as_str(),
            true,
            false,
            true,
            |s: &mut State| s.close_channel_sheet(),
        ));
    } else if !up {
        foot = foot.child(mini_button(
            &format!("channel-qr-retry-{name}"),
            shared_word("gui.conn.w_retry", "Try again").as_str(),
            true,
            false,
            !state.channels_busy,
            move |s: &mut State| s.start_channel(&owner),
        ));
    }
    col()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0)
        .child(status)
        .child(foot)
}

fn channel_form_body(state: &State, channel: &ChannelRow, name: &str) -> El {
    let live = channel_conn_state(channel) == ChannelConnState::Live;
    let mut body = col()
        .key("channel-form-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .padding(18.0)
        .pt(14.0)
        .gap(16.0);
    if let Some(message) = &state.channels_status {
        body = body.child(
            label(message.as_str(), 12.0, 500.0, CLAY)
                .key("channel-status")
                .wrap_anywhere(),
        );
    }
    if let Some(url) = channel_console_url(name).filter(|_| !live) {
        let said = hub_fill(
            "gui.conn.guide",
            "Create these in {name}'s developer console, then paste them below.",
            &[("name", &channel_name(channel))],
        );
        let open = shared_word("gui.conn.apply", "Open console");
        let url_owned = url.to_owned();
        body = body.child(
            rune::row()
                .key("channel-guide")
                .role("link")
                .label(said.as_str())
                .focusable(true)
                .w_full()
                .center_y()
                .gap(12.0)
                .padding(11.0)
                .pl(14.0)
                .radius(10.0)
                .fill(color(SURFACE))
                .border_sides([1.0; 4], color(LINE_SOFT))
                .hover_fill(color(WASH))
                .child(
                    label(said.as_str(), 12.5, 450.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere(),
                )
                .child(
                    rune::row()
                        .key("channel-guide-open")
                        .gap(3.0)
                        .center_y()
                        .child(label(open.as_str(), 12.5, 500.0, TEXT))
                        .child(glyph(&icons::EXTERNAL, 12.0, TEXT)),
                )
                .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&url_owned, tx)),
        );
    }
    let Some((_, edits)) = state
        .channel_form
        .as_ref()
        .filter(|(form_name, _)| form_name == name)
    else {
        body = body.child(label(
            shared_word(
                "gui.conn.line_read_failed",
                "Couldn't read this channel's fields",
            )
            .as_str(),
            12.5,
            450.0,
            MUTED,
        ));
        return body;
    };
    if channel.fields.iter().any(|field| field.set) {
        body = body.child(label(
            shared_word(
                "gui.conn.keep_hint",
                "Leave a saved field blank to keep it.",
            )
            .as_str(),
            12.0,
            450.0,
            FAINT,
        ));
    }
    let required: Vec<&ChannelEdit> = edits.iter().filter(|edit| edit.required).collect();
    for (group, fields) in channel_fields_group(name, &required) {
        let mut block = col().w_full().gap(8.0);
        if let Some(title) = group {
            let key =
                if title.starts_with(shared_word("gui.conn.g_imap", "Receiving (IMAP)").as_str()) {
                    "imap"
                } else {
                    "smtp"
                };
            block = block.child(
                label(title.as_str(), 12.0, 600.0, MUTED).key(format!("channel-group-{key}")),
            );
        }
        for edit in fields {
            block = block.child(channel_field_view(edit));
        }
        body = body.child(block);
    }
    let optional: Vec<&ChannelEdit> = edits.iter().filter(|edit| !edit.required).collect();
    if !optional.is_empty() {
        let title = hub_fill(
            "gui.conn.advanced",
            "Optional settings ({n})",
            &[("n", &optional.len().to_string())],
        );
        let expanded = state.channel_advanced_open;
        let mut adv = col().w_full().gap(8.0).child(
            rune::row()
                .key("channel-advanced")
                .role("button")
                .label(title.as_str())
                .checked(expanded)
                .focusable(true)
                .h(28.0)
                .gap(5.0)
                .center_y()
                .child(glyph(&icons::CHEVRON_RIGHT, 12.0, MUTED))
                .child(label(title.as_str(), 12.0, 500.0, MUTED))
                .on_press(State::toggle_channel_advanced),
        );
        if expanded {
            for edit in optional {
                adv = adv.child(channel_field_view(edit));
            }
        }
        body = body.child(adv);
    }
    let ready = edits
        .iter()
        .filter(|edit| edit.required)
        .all(|edit| edit.stored || !edit.value.text.trim().is_empty());
    let dirty = edits.iter().any(|edit| !edit.value.text.trim().is_empty());
    let mut foot = rune::row()
        .key("channel-form-foot")
        .w_full()
        .gap(9.0)
        .center_y()
        .padding(14.0)
        .pl(20.0)
        .pr(20.0)
        .pb(18.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    if channel.enabled {
        let owner = name.to_owned();
        foot = foot.child(text_button(
            &format!("channel-disconnect-{name}"),
            shared_word("gui.conn.disconnect", "Disconnect").as_str(),
            !state.channels_busy,
            move |s: &mut State| s.toggle_channel(&owner),
        ));
    }
    foot = foot.child(
        label(
            if dirty {
                shared_word("gui.conn.foot_dirty", "Unsaved")
            } else {
                String::new()
            }
            .as_str(),
            12.0,
            450.0,
            FAINT,
        )
        .grow(1.0)
        .min_w(0.0),
    );
    let save_label = if live {
        shared_word("gui.agent.save", "Save")
    } else {
        shared_word("gui.conn.connect", "Connect")
    };
    foot = foot.child(mini_button(
        "channel-save",
        save_label.as_str(),
        true,
        false,
        ready && !state.channels_busy,
        |s: &mut State| s.save_channel(),
    ));
    body.child(foot).scroll_bar_styled(overlay_bar())
}

#[cfg(test)]
mod picker_geometry_tests {
    use super::agent_picker_placement;

    #[test]
    fn the_picker_keeps_the_web_client_geometry() {
        let bounds = [200.0, 100.0, 720.0, 600.0];
        let (w, h, above) =
            agent_picker_placement(Some([300.0, 150.0, 200.0, 34.0]), bounds, 1060.0, 730.0);
        assert_eq!((w, h, above), (400.0, 400.0, false));
        let (w, h, above) =
            agent_picker_placement(Some([100.0, 412.0, 200.0, 34.0]), bounds, 1060.0, 730.0);
        assert_eq!((w, h, above), (560.0, 270.0, false));
        let (w, h, above) =
            agent_picker_placement(Some([600.0, 650.0, 100.0, 30.0]), bounds, 1060.0, 730.0);
        assert_eq!((w, h, above), (320.0, 400.0, true));
        let (w, h, above) =
            agent_picker_placement(Some([600.0, 100.0, 100.0, 30.0]), bounds, 1060.0, 730.0);
        assert_eq!((w, h, above), (320.0, 400.0, false));
    }
}
