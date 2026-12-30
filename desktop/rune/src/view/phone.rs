//! Phone tab strip, navigation drawer and page scroll tracking.

use super::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum PhoneTab {
    Chat,
    Agents,
    Skills,
    Memory,
    Tasks,
}

const PHONE_TABS: [PhoneTab; 5] = [
    PhoneTab::Chat,
    PhoneTab::Agents,
    PhoneTab::Skills,
    PhoneTab::Memory,
    PhoneTab::Tasks,
];

/// The tab the open page lights, or None on a page the strip does not carry.
pub(super) fn phone_active_tab(state: &State) -> Option<PhoneTab> {
    if state.settings_open || state.onboard_open || state.export_open || state.lightbox.is_some() {
        return None;
    }
    if state.trajectory_open || state.knowledge_open || state.dag_open {
        return None;
    }
    if state.extagents_open {
        return Some(PhoneTab::Agents);
    }
    if state.skills_open {
        return Some(PhoneTab::Skills);
    }
    if state.memory_open {
        return Some(PhoneTab::Memory);
    }
    if state.tasks_open {
        return Some(PhoneTab::Tasks);
    }
    Some(PhoneTab::Chat)
}

pub(super) fn phone_tabs_visible(state: &State) -> bool {
    !(state.preview_page.is_some()
        || state.settings_open
        || state.onboard_open
        || state.export_open
        || state.lightbox.is_some()
        || state.upgrade_card.is_some())
}

fn phone_tab_parts(tab: PhoneTab) -> (&'static str, &'static str, &'static Icon) {
    match tab {
        PhoneTab::Chat => ("phone-tab-chat", "gui.nav.chat", &icons::BUBBLE_CHAT),
        PhoneTab::Agents => ("phone-tab-agents", "gui.nav.hub", &icons::AGENTS_GLYPH),
        PhoneTab::Skills => ("phone-tab-skills", "gui.nav.skills_tools", &icons::TOOLS),
        PhoneTab::Memory => ("phone-tab-memory", "gui.nav.mem", &icons::MEMORY),
        PhoneTab::Tasks => ("phone-tab-tasks", "gui.nav.tasks_board", &icons::TASKS),
    }
}

pub(super) fn page_scroll(viewport: El, key: &'static str) -> El {
    viewport
        .key(key)
        .on_scroll_offset_state(move |s: &mut State, pos, tx| s.phone_bar.scroll(key, pos, tx))
        .on_unmount(move |s: &mut State, _| {
            if s.phone_bar.viewport == Some(key) {
                s.phone_bar.reset();
            }
        })
        .scroll_bar_styled(overlay_bar())
}

pub(super) fn phone_tabs(state: &State, layout: Layout) -> El {
    let active = phone_active_tab(state);
    let folded = active.is_some() && state.phone_bar.folded;
    let ease_out = |seconds| {
        if motion_allowed() {
            Anim::new(Curve::tween(seconds, Easing::EASE_OUT))
        } else {
            Anim::INSTANT
        }
    };
    let ease = |seconds| {
        if motion_allowed() {
            Anim::new(Curve::tween(seconds, Easing::EASE))
        } else {
            Anim::INSTANT
        }
    };
    let inner =
        (layout.width - layout.safe_left - layout.safe_right - 2.0 * PHONE_TAB_BAR_MARGIN - 8.0)
            .max(0.0);
    let width = inner / PHONE_TABS.len() as f32;
    let mut tabs = row().w_full().h_full();
    if !folded && let Some(index) = PHONE_TABS.iter().position(|&tab| Some(tab) == active) {
        tabs = tabs.child(
            el().key("phone-tab-indicator")
                .absolute(index as f32 * width, 0.0)
                .size(width, PHONE_TAB_BAR_HEIGHT - 8.0)
                .radius((PHONE_TAB_BAR_HEIGHT - 8.0) / 2.0)
                .fill(color(BASE).alpha(0.78))
                .box_shadow(shadow(1.0, 2.0, 0.0, color(RING_2)))
                .frame_motion(ease_out(0.32))
                .transition(if motion_allowed() {
                    Transition::opacity()
                } else {
                    Transition::none()
                })
                .transition_motion(ease(0.1), ease(0.1))
                .a11y_hidden(),
        );
    }
    for tab in PHONE_TABS {
        let (key, title, icon) = phone_tab_parts(tab);
        let title = shared_word(title, title);
        let current = active == Some(tab);
        if folded && !current {
            continue;
        }
        let ink = if current { TEXT } else { MUTED };
        let mut control = if folded { row() } else { col() }
            .key(key)
            .role("button")
            .label(title.as_str())
            .focusable(true)
            .w(if folded { 148.0 } else { width })
            .min_w(0.0)
            .px(if folded { 12.0 } else { 2.0 })
            .h_full()
            .center()
            .gap(if folded { 6.0 } else { 2.0 })
            .radius(if folded {
                20.0
            } else {
                PHONE_TAB_BAR_HEIGHT / 2.0
            })
            .transition(if motion_allowed() {
                Transition::opacity()
            } else {
                Transition::none()
            })
            .transition_motion(ease(0.14), ease(0.1))
            .cursor(rune::Cursor::Pointer)
            .child(glyph(icon, 20.0, ink))
            .child(
                label(
                    title.as_str(),
                    11.0,
                    if current { 600.0 } else { 400.0 },
                    ink,
                )
                .truncate(),
            );
        if !current && motion_allowed() {
            control = control.enter_delay(0.16);
        }
        if current {
            control = control.current(rune::Current::Page);
        }
        control = control.on_press(move |s: &mut State, tx: &mut rune::Tx| {
            if folded {
                s.phone_bar.expand(tx.clock());
                return;
            }
            if current {
                if let Some(key) = s.phone_bar.viewport {
                    tx.release_stick_bottom(key);
                    tx.scroll_to(key, 0.0, 0.0);
                }
                return;
            }
            s.phone_bar.reset();
            match tab {
                PhoneTab::Chat => s.show_conversation(),
                PhoneTab::Agents => s.open_extagents(),
                PhoneTab::Skills => s.open_skills(),
                PhoneTab::Memory => s.open_memory(),
                PhoneTab::Tasks => s.open_tasks(),
            }
        });
        tabs = tabs.child(control);
    }
    let bar = col()
        .key("phone-tabs")
        .frame_motion(ease_out(0.28))
        .on_mount(|s: &mut State, _| s.phone_bar.visible = true)
        .on_unmount(|s: &mut State, _| s.phone_bar = Default::default())
        .role("navigation")
        .label(crate::i18n::localize("Views".into()))
        .radius(if folded {
            20.0
        } else {
            PHONE_TAB_BAR_HEIGHT / 2.0
        })
        .fill(color(PANEL).alpha(0.82))
        .backdrop_blur(rune::BackdropBlur::new(18.0).saturate(1.4))
        .border_sides([1.0; 4], color(RULE).alpha(0.7))
        .box_shadow(shadow(1.0, 2.0, 0.0, Color::BLACK.alpha(0.06)))
        .box_shadow(shadow(6.0, 24.0, -10.0, Color::BLACK.alpha(0.28)))
        .child(tabs);
    let bottom = Some(layout.tab_bar_bottom());
    if folded {
        bar.pin(Some((layout.width - 148.0) / 2.0), None, None, bottom)
            .size(148.0, 40.0)
    } else {
        bar.pin(
            Some(PHONE_TAB_BAR_MARGIN + layout.safe_left),
            None,
            Some(PHONE_TAB_BAR_MARGIN + layout.safe_right),
            bottom,
        )
        .h(PHONE_TAB_BAR_HEIGHT)
        .padding(4.0)
    }
}

/// The rail drawer and the shade behind it, on a narrow window whose reader
/// opened the navigation: the strip covers the page up to the rail's width.
pub(super) fn phone_nav_drawer(state: &State, layout: Layout) -> Vec<El> {
    if !state.nav_drawer_open {
        return Vec::new();
    }
    let width = rail_drawer_width(state.rail_width, layout.width);
    vec![
        rune_kit::scrim("phone-nav-scrim", |s: &mut State| s.close_navigation())
            .fill(color(Tone::fixed(0x000000)).alpha(0.5)),
        col()
            .key("phone-nav-drawer")
            .absolute(0.0, 0.0)
            .w(width)
            .h_full()
            .box_shadow(popover_shadow(light_mode()))
            .child(rail(state, width, layout, true)),
    ]
}
