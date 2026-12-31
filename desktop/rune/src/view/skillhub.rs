//! Skillhub search, shelf, installation and removal dialogs.

use super::*;

fn routing_box(state: &State, width: f32, wrapped: bool) -> El {
    let hub_label = shared_word(
        "gui.skillsTools.skills.hub_title",
        "Use 110k+ skills from EverMind Skill Hub",
    );
    let searched = state
        .hub_stats
        .as_ref()
        .map(|stats| stats.searched.to_string())
        .unwrap_or_else(|| "\u{2014}".into());
    let used = state
        .hub_stats
        .as_ref()
        .map(|stats| stats.used.to_string())
        .unwrap_or_else(|| "\u{2014}".into());
    let unit = shared_word("gui.skillsTools.hub.stat_unit", "skills");
    let stat = |key: &str, label: &str, value: &str, first: bool| {
        let mut cell = col()
            .key(key)
            .pr(16.0)
            .pl(if first && wrapped { 0.0 } else { 16.0 })
            .gap(2.0)
            .shrink_by(0.0);
        if !(first && wrapped) {
            cell = cell.border_sides([0.0, 0.0, 0.0, 1.0], color(ST_HUB_BORDER));
        }
        cell.child(plain(label, 11.5, 400.0, FAINT)).child(
            row()
                .gap(4.0)
                .items_baseline()
                .child(
                    text(value.to_owned())
                        .font(TextStyle::new(19.0, 700.0).mono().lh(21.85))
                        .color(color(TEXT)),
                )
                .child(plain(unit.clone(), 11.5, 400.0, MUTED)),
        )
    };
    let turn_on = !state.skill_hub_on;
    let mut stats = row()
        .key("hub-stats")
        .role("group")
        .label(shared_word(
            "gui.skillsTools.hub.stats_aria",
            "Skillhub totals",
        ))
        .gap(0.0)
        .shrink_by(0.0)
        .child(stat(
            "hub-stat-searched",
            &shared_word("gui.skillsTools.hub.stat_searched", "Searched so far"),
            &searched,
            true,
        ))
        .child(stat(
            "hub-stat-used",
            &shared_word("gui.skillsTools.hub.stat_used", "Used so far"),
            &used,
            false,
        ));
    if wrapped {
        stats = stats
            .w_full()
            .pt(10.0)
            .border_sides([1.0, 0.0, 0.0, 0.0], color(ST_HUB_BORDER));
    }
    let radius = (width * 0.88 * 0.55).max(1.0);
    let glow = el()
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .radial_gradient(
            [0.88, 0.20],
            [radius, radius],
            [(0.0, color(ST_HUB_GLOW)), (1.0, Color::TRANSPARENT)],
        )
        .a11y_hidden();
    let mut bento = row()
        .key("hub-routing")
        .w_full()
        .center_y()
        .gap(15.0)
        .padding(16.0)
        .px(18.0)
        .radius(16.0)
        .clip_rounded(16.0)
        .border_layout()
        .fill(color(ST_HUB_BG))
        .border_sides([1.0; 4], color(ST_HUB_BORDER))
        .box_shadows_slice(&elevation(light_mode()))
        .child(glow)
        .child(st_tile(TileTone::Amber, 42.0, &icons::SPARKLES, 20.0))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(0.0)
                .child(
                    row()
                        .gap(8.0)
                        .center_y()
                        .mb(3.0)
                        .child(
                            text(
                                shared_word("gui.skillsTools.skills.hub_card", "Skill Hub")
                                    .to_uppercase(),
                            )
                            .font(TextStyle::new(11.0, 600.0).mono().lh(16.5).tracking(0.88))
                            .color(color(AMBER)),
                        )
                        .child(st_pill(
                            shared_word(
                                if state.skill_hub_on {
                                    "gui.skillsTools.hub.on"
                                } else {
                                    "gui.skillsTools.hub.off"
                                },
                                if state.skill_hub_on { "On" } else { "Off" },
                            ),
                            PillTone::Hub,
                        )),
                )
                .child(plain(hub_label.clone(), 14.5, 600.0, TEXT))
                .child(
                    plain(
                        shared_word(
                            "gui.skillsTools.skills.hub_sub",
                            "While on, Raven automatically searches skills in EverMind Skill Hub.",
                        ),
                        12.5,
                        400.0,
                        MUTED,
                    )
                    .mt(2.0)
                    .wrap_anywhere(),
                ),
        )
        .child(stats)
        .child(st_switch(
            "skill-hub-switch",
            state.skill_hub_on,
            &hub_label,
            None,
            !state.ext_busy,
            move |s: &mut State| s.set_skill_hub(turn_on),
        ));
    if wrapped {
        bento = bento.flex_wrap();
    }
    bento
}

fn hub_sort_label(sort: HubSort) -> String {
    match sort {
        HubSort::Rank => shared_word("gui.skillsTools.hub.sort_rank", "Best match"),
        HubSort::Score => shared_word("gui.skillsTools.hub.sort_score", "Quality score"),
        HubSort::Installs => shared_word("gui.skillsTools.hub.sort_installs", "Installs"),
    }
}

fn hub_sort_menu(state: &State) -> El {
    let sort = state.hub_sort;
    let sort_name = shared_word("gui.skillsTools.hub.sort", "Sort");
    let mut wrap = col().gap(4.0);
    let current_label = hub_sort_label(sort);
    let button = row()
        .key("hub-sort")
        .role("combobox")
        .label(sort_name.clone())
        .has_popup(HasPopup::Listbox)
        .expanded(state.hub_sort_open)
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .h(32.0)
        .px(8.0)
        .gap(6.0)
        .center_y()
        .radius(8.0)
        .border_layout()
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .child(plain(current_label, 13.0, 400.0, TEXT))
        .child(glyph(&icons::CHEVRON_DOWN, 12.0, MUTED))
        .on_press(State::toggle_hub_sort_menu);
    wrap = wrap.child(button);
    if state.hub_sort_open {
        let mut menu = col()
            .key("hub-sort-menu")
            .role("listbox")
            .label(sort_name)
            .w_fit()
            .min_w(150.0)
            .padding(5.0)
            .gap(2.0)
            .radius(10.0)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .box_shadow(popover_shadow(light_mode()));
        for option in [HubSort::Rank, HubSort::Score, HubSort::Installs] {
            let label_text = hub_sort_label(option);
            let selected = state.hub_sort == option;
            menu = menu.child(
                row()
                    .key(match option {
                        HubSort::Rank => "hub-sort-rank",
                        HubSort::Score => "hub-sort-score",
                        HubSort::Installs => "hub-sort-installs",
                    })
                    .role("option")
                    .label(label_text.clone())
                    .checked(selected)
                    .focusable(true)
                    .w_full()
                    .center_y()
                    .gap(7.0)
                    .px(9.0)
                    .py(6.0)
                    .radius(7.0)
                    .fill(if selected {
                        color(ST_TRAY)
                    } else {
                        Color::TRANSPARENT
                    })
                    .hover_fill(color(SURFACE))
                    .child(plain(
                        label_text,
                        12.5,
                        if selected { 600.0 } else { 400.0 },
                        if selected { TEXT } else { MUTED },
                    ))
                    .on_press(move |s: &mut State| s.hub_sort_by(option)),
            );
        }
        wrap = wrap.child(menu);
    }
    wrap
}

fn hub_skeleton(cols: usize, cell_w: f32) -> El {
    let inner = (cell_w - 34.0).max(0.0);
    let mut cards = Vec::new();
    for index in 0..3 {
        cards.push(
            col()
                .key(format!("hub-skel-{index}"))
                .w_full()
                .gap(11.0)
                .padding(15.0)
                .px(16.0)
                .radius(15.0)
                .border_layout()
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .child(st_wait_bar(inner * 0.46, 14.0))
                .child(st_wait_bar(inner * 0.88, 11.0))
                .child(st_wait_bar(inner * 0.62, 11.0))
                .child(st_wait_bar(inner, 22.0)),
        );
    }
    col()
        .key("hub-loading")
        .w_full()
        .role("status")
        .label(shared_word("gui.skillsTools.hub.loading", "Loading"))
        .child(card_grid(cards, cols, cell_w, 14.0))
}

fn hub_state_box(state: &State) -> El {
    let error = state.hub_err.is_some();
    let title = shared_word(
        if error {
            "gui.skillsTools.hub.error_title"
        } else {
            "gui.skillsTools.hub.empty_title"
        },
        if error {
            "Cannot reach EverMind Skillhub"
        } else {
            "No matching skill in Skillhub"
        },
    );
    let sub = shared_word(
        if error {
            "gui.skillsTools.hub.error_sub"
        } else {
            "gui.skillsTools.hub.empty_sub"
        },
        if error {
            "Skills already installed locally are unaffected. Check the network and retry."
        } else {
            "Try another wording, or clear the category filter to see everything."
        },
    );
    let action_label = if error {
        shared_word("gui.skillsTools.hub.retry", "Retry")
    } else {
        shared_word("gui.skillsTools.hub.reset", "Clear filters")
    };
    let mut action = st_button(
        if error { "hub-retry" } else { "hub-reset" },
        action_label.as_str(),
        if error {
            StButtonStyle::Primary
        } else {
            StButtonStyle::Normal
        },
        false,
        true,
        if error { Some(&icons::RELOAD) } else { None },
    );
    action = if error {
        action.on_press(|s: &mut State| s.hub_load(false))
    } else {
        action.on_press(State::hub_reset)
    };
    let mut box_el = col()
        .key(if error {
            "hub-state-error"
        } else {
            "hub-state-empty"
        })
        .w_full()
        .items_center()
        .gap(8.0)
        .padding(20.0)
        .py(34.0)
        .radius(14.0)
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
                .child(glyph(
                    if error { &icons::ALERT } else { &icons::SEARCH },
                    22.0,
                    FAINT,
                )),
        )
        .child(plain(title, 14.5, 600.0, TEXT))
        .child(
            plain(sub, 13.0, 400.0, MUTED)
                .wrap_anywhere()
                .max_w(ch_units(13.0, 46.0)),
        );
    if error && let Some(detail) = &state.hub_err {
        box_el = box_el.child(st_inline_err("hub-error-detail", detail.as_str()));
    }
    box_el.child(action)
}

fn hub_card(state: &State, item: &HubItem, cell_w: f32, column: usize) -> Vec<El> {
    let copies = state.hub_copies_for(item);
    let installed = copies.global || copies.project;
    let other = if copies.global == copies.project {
        None
    } else if copies.global {
        Some(HubScope::Project)
    } else {
        Some(HubScope::Global)
    };
    let mut scopes: Vec<String> = Vec::new();
    if copies.global {
        scopes.push(hub_scope_label(HubScope::Global));
    }
    if copies.project {
        scopes.push(hub_scope_label(HubScope::Project));
    }
    let scopes_label = scopes.join(" + ");
    let installing = state.hub_install_busy && state.hub_install_id == item.id;
    let removing = state.hub_remove_busy;
    let inner_w = (cell_w - 34.0).max(0.0);
    let card_bg = col()
        .key(format!("hub-card-{}", item.id))
        .grid_place(column, 1, 0, 4)
        .w(cell_w)
        .radius(15.0)
        .border_layout()
        .fill(color(PAPER))
        .border_sides(
            [1.0; 4],
            color(if installed { ST_HUB_BORDER } else { RULE }),
        )
        .box_shadow(shadow(
            1.0,
            2.0,
            0.0,
            Color::srgb_u8(35, 28, 18).alpha(0.04),
        ));
    let open_id = item.id.clone();
    let name_el = row()
        .key(format!("hub-open-{}", item.id))
        .role("button")
        .label(item.name.clone())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .hover_group_pointer()
        .min_w(0.0)
        .on_press(move |s: &mut State| s.open_hub_detail(&open_id))
        .child(
            plain_mono(item.name.as_str(), 13.5, 600.0, TEXT)
                .truncate()
                .group_color(color(AMBER)),
        );
    let mut tags = row().gap(5.0).center_y().flex_wrap();
    if !item.category.is_empty() {
        tags = tags.child(st_pill(item.category.as_str(), PillTone::Hub));
    }
    if !item.source.is_empty() {
        tags = tags.child(st_pill(item.source.as_str(), PillTone::Neutral));
    }
    if !item.license.is_empty() {
        tags = tags.child(st_pill(item.license.as_str(), PillTone::Neutral));
    }
    if installed {
        tags = tags.child(st_pill(
            shared_fill(
                "gui.skillsTools.hub.installed",
                "Installed \u{b7} {scopes}",
                &[("scopes", &scopes_label)],
            ),
            PillTone::Ok,
        ));
    }
    let head = row()
        .grid_place(column, 1, 0, 1)
        .w(inner_w)
        .ml(17.0)
        .pt(16.0)
        .items_start()
        .gap(11.0)
        .min_w(0.0)
        .child(st_tile(
            category_tone(item.category.as_str()),
            30.0,
            &icons::SPARKLES,
            15.0,
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(name_el)
                .child(tags),
        );
    let desc = plain(item.description.as_str(), 12.5, 400.0, MUTED)
        .grid_place(column, 1, 1, 1)
        .w(inner_w)
        .ml(17.0)
        .min_w(0.0)
        .max_lines(2);
    let mut tag_list = row()
        .key(format!("hub-tags-{}", item.id))
        .grid_place(column, 1, 2, 1)
        .w(inner_w)
        .ml(17.0)
        .min_w(0.0)
        .gap(5.0)
        .flex_wrap();
    for tag in &item.tags {
        tag_list = tag_list.child(
            row()
                .px(6.0)
                .py(1.0)
                .radius(6.0)
                .fill(color(RAISED))
                .child(plain_mono(format!("#{tag}"), 11.0, 400.0, FAINT)),
        );
    }
    let pct = (item.quality_score * 100.0).round().clamp(0.0, 100.0) as f32;
    let score_text = format!("{:.2}", item.quality_score);
    let meter = row()
        .gap(5.0)
        .center_y()
        .help(shared_fill(
            "gui.skillsTools.hub.fact_score",
            "Quality score {score}",
            &[("score", &score_text)],
        ))
        .child(
            row()
                .w(44.0)
                .h(5.0)
                .radius(2.5)
                .clip_rounded(2.5)
                .fill(color(RAISED))
                .child(
                    el().w(44.0 * pct / 100.0)
                        .h_full()
                        .radius(2.5)
                        .fill(color(AMBER)),
                ),
        )
        .child(plain_mono(score_text, 11.5, 400.0, FAINT));
    let metrics = row()
        .gap(10.0)
        .center_y()
        .flex_wrap()
        .min_w(0.0)
        .child(meter)
        .child(
            row()
                .gap(3.0)
                .center_y()
                .child(glyph(&icons::DOWNLOAD, 12.0, FAINT))
                .child(plain(fmt_count(item.install_count), 11.5, 400.0, FAINT)),
        )
        .child(
            row()
                .gap(3.0)
                .center_y()
                .child(glyph(&icons::STAR, 12.0, FAINT))
                .child(plain(fmt_count(item.github_star), 11.5, 400.0, FAINT)),
        );
    let mut actions = row()
        .gap(7.0)
        .center_y()
        .flex_wrap()
        .grow(1.0)
        .justify_end();
    if installed {
        let item_ask = item.clone();
        let copies_ask = copies.clone();
        actions = actions.child(
            st_button(
                &format!("hub-remove-{}", item.id),
                &shared_word("gui.skillsTools.hub.remove", "Uninstall"),
                StButtonStyle::Ghost,
                true,
                !removing,
                None,
            )
            .on_press(move |s: &mut State| {
                s.ask_remove_hub_skill(&item_ask, &copies_ask);
            }),
        );
    }
    if let Some(other_scope) = other {
        let install_id = item.id.clone();
        let label = shared_fill(
            "gui.skillsTools.hub.install_other",
            "Also install to {scope}",
            &[("scope", &hub_scope_label(other_scope))],
        );
        actions = actions.child(
            st_button(
                &format!("hub-install-other-{}", item.id),
                &label,
                StButtonStyle::Normal,
                true,
                true,
                None,
            )
            .on_press(move |s: &mut State| {
                s.open_hub_install(&install_id, Some(other_scope));
            }),
        );
    }
    if !installed {
        let install_id = item.id.clone();
        actions = actions.child(
            st_button(
                &format!("hub-install-{}", item.id),
                &shared_word("gui.skillsTools.hub.install", "Install"),
                StButtonStyle::Primary,
                true,
                !installing,
                Some(&icons::DOWNLOAD),
            )
            .on_press(move |s: &mut State| {
                s.open_hub_install(&install_id, None);
            }),
        );
    }
    let foot = row()
        .grid_place(column, 1, 3, 1)
        .w(inner_w)
        .ml(17.0)
        .center_y()
        .flex_wrap()
        .justify_between()
        .gap(10.0)
        .pt(10.0)
        .pb(13.0)
        .border_layout()
        .border_sides([1.0, 0.0, 0.0, 0.0], color(ST_TRAY_LINE))
        .child(metrics)
        .child(actions);
    vec![card_bg, head, desc, tag_list, foot]
}

fn hub_grid(state: &State, rows: &[HubItem], cols: usize, cell_w: f32) -> El {
    let cols = cols.max(1);
    let tracks: Vec<rune::GridTrack> = (0..cols)
        .map(|_| rune::GridTrack::new(300.0, 1.0))
        .collect();
    let mut grid = col().w_full().gap(14.0);
    for chunk in rows.chunks(cols) {
        let mut line = el().w_full().grid_columns(&tracks).gaps(10.0, 14.0);
        for (col, item) in chunk.iter().enumerate() {
            for part in hub_card(state, item, cell_w, col) {
                line = line.child(part);
            }
        }
        grid = grid.child(line);
    }
    grid
}

fn hub_shelf(state: &State, width: f32, window_width: f32) -> El {
    let rows = hub_sorted(&state.hub_items, state.hub_sort);
    let open_site = is_http_url(&state.hub_base);
    let total_text = if state.hub_loaded {
        state.hub_total.to_string()
    } else {
        "\u{2014}".into()
    };
    let mut head = row()
        .key("hub-shelf-head")
        .w_full()
        .center_y()
        .gap(8.0)
        .flex_wrap()
        .px(2.0)
        .pt(2.0)
        .child(
            el().size(6.0, 6.0)
                .radius(3.0)
                .fill(color(WARM))
                .box_shadow(shadow(0.0, 0.0, 3.0, color(WARM).alpha(0.20))),
        )
        .child(plain(
            shared_word("gui.skillsTools.hub.title", "Skillhub"),
            13.0,
            650.0,
            TEXT,
        ))
        .child(
            row()
                .px(7.0)
                .py(1.0)
                .radius(99.0)
                .fill(color(RAISED))
                .child(
                    text(total_text)
                        .font(TextStyle::new(11.0, 600.0).mono().lh(16.5))
                        .color(color(MUTED)),
                ),
        )
        .child(plain(
            shared_word("gui.skillsTools.hub.sub", "Browse and install locally"),
            12.0,
            400.0,
            FAINT,
        ))
        .child(el().grow(1.0));
    let refresh_label = shared_word("gui.skillsTools.hub.refresh", "Refresh");
    let mut refresh = st_button(
        "hub-refresh",
        refresh_label.as_str(),
        StButtonStyle::Ghost,
        true,
        true,
        Some(&icons::RELOAD),
    );
    refresh = refresh.on_press(|s: &mut State| s.hub_load(false));
    let mut actions = row().gap(6.0).center_y().shrink_by(0.0).child(refresh);
    if open_site {
        let base = state.hub_base.clone();
        actions = actions.child(
            row()
                .key("hub-open-site")
                .role("button")
                .label(shared_word(
                    "gui.skillsTools.hub.open_site",
                    "Open in Skillhub",
                ))
                .focusable(true)
                .gap(4.0)
                .center_y()
                .child(plain(
                    shared_word("gui.skillsTools.hub.open_site", "Open in Skillhub"),
                    12.0,
                    500.0,
                    AMBER,
                ))
                .child(glyph(&icons::ARROW_UP_RIGHT, 12.0, AMBER))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.open_link(&base, tx);
                }),
        );
    }
    head = head.child(actions);
    let mut chips = row()
        .key("hub-categories")
        .role("group")
        .label(shared_word("gui.skillsTools.hub.categories", "Categories"))
        .gap(4.0)
        .flex_wrap()
        .grow(1.0)
        .min_w(0.0)
        .child(hub_chip(
            "hub-cat-all",
            &shared_word("gui.skillsTools.hub.categories_all", "All"),
            state.hub_cat.is_empty(),
            "",
        ));
    for category in HUB_CATEGORIES {
        chips = chips.child(hub_chip(
            &format!("hub-cat-{category}"),
            category,
            state.hub_cat == category,
            category,
        ));
    }
    let bar = row()
        .key("hub-bar")
        .w_full()
        .center_y()
        .gap(10.0)
        .flex_wrap()
        .child(st_search_box(
            &state.hub_query,
            "hub-search",
            &shared_word(
                "gui.skillsTools.hub.search",
                "Search Skillhub in one sentence...",
            ),
            248.0,
            32.0,
            false,
            |s: &mut State| &mut s.hub_query,
        ))
        .child(chips)
        .child(hub_sort_menu(state));
    let mut shelf = col()
        .key("hub-shelf")
        .w_full()
        .gap(11.0)
        .child(head)
        .child(bar);
    let (cols, cell_w) = grid_columns(width, 300.0, 14.0);
    if state.hub_loading && rows.is_empty() {
        shelf = shelf.child(hub_skeleton(cols, cell_w));
    } else if !state.hub_loading && state.hub_err.is_some() && rows.is_empty() {
        shelf = shelf.child(hub_state_box(state));
    } else if !state.hub_loading && state.hub_err.is_none() && state.hub_loaded && rows.is_empty() {
        shelf = shelf.child(hub_state_box(state));
    }
    if !rows.is_empty() {
        shelf = shelf.child(hub_grid(state, &rows, cols, cell_w));
        let more_text = shared_fill(
            "gui.skillsTools.hub.more",
            "Showing 1-{shown} of {total}",
            &[
                ("shown", &rows.len().to_string()),
                ("total", &state.hub_total.to_string()),
            ],
        );
        let mut more = row()
            .key("hub-more")
            .w_full()
            .center_y()
            .justify_center()
            .gap(12.0)
            .pt(2.0)
            .child(plain(more_text, 12.0, 400.0, FAINT));
        if state.hub_more {
            let button = st_button(
                "hub-load-more",
                &shared_word("gui.skillsTools.hub.load_more", "Load more"),
                StButtonStyle::Normal,
                true,
                !state.hub_loading,
                None,
            );
            more = more.child(if state.hub_loading {
                button
            } else {
                button.on_press(|s: &mut State| s.hub_load(true))
            });
        }
        shelf = shelf.child(more);
    }
    if let Some(error) = &state.hub_err
        && !rows.is_empty()
    {
        shelf = shelf.child(st_inline_err("hub-error-inline", error.as_str()));
    }
    let _ = window_width;
    shelf
}

fn hub_chip(key: &str, label_text: &str, selected: bool, category: &str) -> El {
    let category = category.to_owned();
    let mut chip = row()
        .key(key)
        .role("button")
        .label(label_text.to_owned())
        .checked(selected)
        .focusable(true)
        .focus_ring(2.0, 1.0, color(FOCUS_WARM))
        .h(27.0)
        .px(9.0)
        .center()
        .radius(7.0)
        .border_layout()
        .fill(if selected {
            color(SEG_ON)
        } else {
            Color::TRANSPARENT
        })
        .border_sides(
            [1.0; 4],
            if selected {
                color(FOCUS_WARM)
            } else {
                Color::TRANSPARENT
            },
        );
    if selected {
        chip = chip.box_shadow(shadow(1.0, 2.0, 0.0, Color::srgb_u8(0, 0, 0).alpha(0.04)));
    }
    chip.child(plain(
        label_text,
        12.5,
        if selected { 600.0 } else { 400.0 },
        if selected { TEXT } else { MUTED },
    ))
    .on_press(move |s: &mut State| s.hub_category(&category))
}

pub(super) fn hub_install_modal(state: &State, layout: Layout) -> Option<El> {
    if state.hub_install_id.is_empty() {
        return None;
    }
    let item = state.hub_install_item()?;
    let copies = state.hub_copies_for(&item);
    let scope = state.hub_scope;
    let conflict = state.hub_conflict_for(&item, scope, &copies) || state.hub_install_conflict;
    let own = match scope {
        HubScope::Global => copies.global,
        HubScope::Project => copies.project,
    };
    let other_scope = match scope {
        HubScope::Global => copies.project.then_some(HubScope::Project),
        HubScope::Project => copies.global.then_some(HubScope::Global),
    };
    let blocked = conflict && !state.hub_overwrite;
    let installing = state.hub_install_busy && state.hub_install_id == item.id;
    let dir_name = hub_dir_name(&item.name);
    let dir = state.effective_project_dir();
    let title = shared_fill(
        "gui.skillsTools.hub.install_title",
        "Install {name}",
        &[("name", &item.name)],
    );
    let scope_name = hub_scope_label(scope);
    let head = row()
        .w_full()
        .center_y()
        .gap(13.0)
        .padding(16.0)
        .px(18.0)
        .pb(14.0)
        .border_layout()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(st_tile(TileTone::Amber, 42.0, &icons::DOWNLOAD, 20.0))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(plain(title.as_str(), 15.5, 600.0, TEXT).truncate())
                .child(
                    row()
                        .gap(6.0)
                        .center_y()
                        .flex_wrap()
                        .child(if !item.category.is_empty() {
                            st_pill(item.category.as_str(), PillTone::Hub)
                        } else {
                            row()
                        })
                        .child(if !item.source.is_empty() {
                            plain(item.source.as_str(), 12.0, 450.0, MUTED)
                        } else {
                            row()
                        })
                        .child(if !item.license.is_empty() {
                            plain("\u{b7}", 12.0, 450.0, MUTED)
                        } else {
                            row()
                        })
                        .child(if !item.license.is_empty() {
                            plain(item.license.as_str(), 12.0, 450.0, MUTED)
                        } else {
                            row()
                        })
                        .child(plain("\u{b7}", 12.0, 450.0, MUTED))
                        .child(plain(
                            shared_fill(
                                "gui.skillsTools.hub.fact_score",
                                "Quality score {score}",
                                &[("score", &format!("{:.2}", item.quality_score))],
                            ),
                            12.0,
                            450.0,
                            MUTED,
                        )),
                ),
        )
        .child(
            st_icon_button(
                "hub-install-close",
                &icons::CLOSE,
                &shared_word("gui.skillsTools.hub.close", "Close"),
                true,
            )
            .on_press(State::close_hub_install),
        );
    let choice_row = |key: &str,
                      label: &str,
                      is_selected: bool,
                      enabled: bool,
                      scope_value: HubScope,
                      content: El|
     -> El {
        let mut row_el = row()
            .key(key)
            .label(label)
            .role("radio")
            .checked(is_selected)
            .focusable(enabled)
            .focus_ring(2.0, 1.0, color(FOCUS_WARM))
            .aria_disabled(!enabled)
            .aria_disabled_pressable(!enabled)
            .w_full()
            .items_start()
            .gap(10.0)
            .padding(12.0)
            .px(13.0)
            .radius(12.0)
            .border_layout()
            .fill(color(if is_selected { ST_HUB_BG } else { PAPER }))
            .border_sides([1.0; 4], color(if is_selected { AMBER } else { RULE }));
        if is_selected {
            row_el = row_el.box_shadow(shadow(0.0, 0.0, 1.0, color(AMBER)));
        }
        if !enabled {
            row_el = row_el.opacity(0.6);
        }
        row_el = row_el.child(
            col()
                .mt(2.0)
                .size(14.0, 14.0)
                .center()
                .radius(7.0)
                .fill(color(if is_selected { AMBER } else { PAPER }))
                .border_sides([1.0; 4], color(if is_selected { AMBER } else { MUTED }))
                .child(
                    el().size(6.0, 6.0)
                        .radius(3.0)
                        .fill(color(PAPER))
                        .opacity(if is_selected { 1.0 } else { 0.0 }),
                ),
        );
        row_el = row_el.child(content);
        if enabled {
            row_el.on_press(move |s: &mut State| s.choose_hub_scope(scope_value))
        } else {
            row_el
        }
    };
    let global_content = col()
        .grow(1.0)
        .min_w(0.0)
        .gap(3.0)
        .child(
            row()
                .gap(7.0)
                .center_y()
                .flex_wrap()
                .child(plain(
                    shared_word("gui.skillsTools.hub.scope_global", "Global"),
                    13.0,
                    600.0,
                    TEXT,
                ))
                .child(st_pill(
                    shared_word(
                        "gui.skillsTools.hub.scope_global_tag",
                        "Available to every project",
                    ),
                    PillTone::Blue,
                )),
        )
        .child(plain_mono(
            format!("~/.raven/workspace/skills/{dir_name}"),
            11.5,
            450.0,
            MUTED,
        ))
        .child(
            plain(
                shared_word(
                    "gui.skillsTools.hub.global_hint",
                    "Follows your account: every session and every project loads it.",
                ),
                12.0,
                450.0,
                FAINT,
            )
            .wrap_anywhere(),
        );
    let mut project_content = col().grow(1.0).min_w(0.0).gap(3.0).child(
        row()
            .gap(7.0)
            .center_y()
            .flex_wrap()
            .child(plain(
                shared_word("gui.skillsTools.hub.scope_project", "Project"),
                13.0,
                600.0,
                TEXT,
            ))
            .child(st_pill(".agents/skills", PillTone::Teal)),
    );
    let project_path_text = match dir.as_deref() {
        Some(dir) => shared_fill(
            "gui.skillsTools.hub.project_path",
            "{dir}/.agents/skills/{name}",
            &[("dir", dir), ("name", &dir_name)],
        ),
        None => shared_word(
            "gui.skillsTools.hub.project_none",
            "No project directory chosen",
        ),
    };
    project_content = project_content.child(plain_mono(project_path_text, 11.5, 450.0, MUTED));
    project_content = project_content.child(
        plain(
            shared_word(
                if dir.is_some() {
                    "gui.skillsTools.hub.project_hint"
                } else {
                    "gui.skillsTools.hub.project_hint_none"
                },
                if dir.is_some() {
                    "Only active inside the chosen project, and it can be committed with the repository."
                } else {
                    "Choose a project directory first, then install into its .agents/skills."
                },
            ),
            12.0,
            450.0,
            FAINT,
        )
        .wrap_anywhere(),
    );
    project_content = project_content.child(
        row()
            .gap(8.0)
            .center_y()
            .flex_wrap()
            .mt(8.0)
            .child(
                col()
                    .gap(4.0)
                    .child(
                        st_button(
                            "hub-install-project-picker",
                            &shared_word(
                                if dir.is_some() {
                                    "gui.skillsTools.hub.project_change"
                                } else {
                                    "gui.skillsTools.hub.project_choose"
                                },
                                if dir.is_some() {
                                    "Change directory"
                                } else {
                                    "Choose directory"
                                },
                            ),
                            StButtonStyle::Normal,
                            true,
                            true,
                            Some(&icons::FOLDER),
                        )
                        .aria_disabled_pressable(true)
                        .on_press(
                            move |s: &mut State, tx: &mut rune::Tx| {
                                toggle_picker_focus(s, tx, ProjectPickerOwner::Install);
                            },
                        ),
                    )
                    .child(project_picker(
                        state,
                        ProjectPickerOwner::Install,
                        dir.as_deref(),
                    )),
            )
            .child(if let Some(dir) = dir.as_deref() {
                plain(
                    shared_fill(
                        "gui.skillsTools.hub.project_current",
                        "Current: {dir}",
                        &[("dir", dir)],
                    ),
                    11.5,
                    450.0,
                    FAINT,
                )
                .wrap_anywhere()
            } else {
                row()
            }),
    );
    let choices = col()
        .key("hub-install-choices")
        .w_full()
        .gap(9.0)
        .child(plain(
            shared_word("gui.skillsTools.hub.install_location", "Install to"),
            12.5,
            600.0,
            TEXT,
        ))
        .child(choice_row(
            "hub-install-scope-global",
            &shared_word("gui.skillsTools.hub.scope_global", "Global"),
            scope == HubScope::Global,
            true,
            HubScope::Global,
            global_content,
        ))
        .child(choice_row(
            "hub-install-scope-project",
            &shared_word("gui.skillsTools.hub.scope_project", "Project"),
            scope == HubScope::Project,
            dir.is_some(),
            HubScope::Project,
            project_content,
        ));
    let mut content = col().w_full().gap(14.0).padding(16.0).px(18.0);

    content = content.child(choices);
    if conflict {
        content = content.child(
            st_callout(
                "hub-install-conflict",
                &shared_fill(
                    "gui.skillsTools.hub.conflict",
                    "{scope} already has a skill with this name. Without overwrite this install is skipped.",
                    &[("scope", &scope_name)],
                ),
                true,
            )
            .role("alert"),
        );
    } else if own {
        content = content.child(st_callout(
            "hub-install-upgrade",
            &shared_fill(
                "gui.skillsTools.hub.upgrade",
                "{scope} already holds this skill; installing again upgrades it.",
                &[("scope", &scope_name)],
            ),
            false,
        ));
    } else if let Some(other) = other_scope {
        content = content.child(st_callout(
            "hub-install-other-note",
            &shared_fill(
                "gui.skillsTools.hub.already_other",
                "Already installed in {other}; installing here adds a second copy to {scope}.",
                &[("other", &hub_scope_label(other)), ("scope", &scope_name)],
            ),
            false,
        ));
    }
    if conflict {
        let overwrite_label = shared_word(
            "gui.skillsTools.hub.overwrite",
            "Replace the same-named skill at the target",
        );
        let checked = state.hub_overwrite;
        content = content.child(
            row()
                .key("hub-overwrite")
                .role("checkbox")
                .label(overwrite_label.clone())
                .checked(checked)
                .focusable(true)
                .gap(8.0)
                .center_y()
                .child(
                    col()
                        .size(16.0, 16.0)
                        .center()
                        .radius(4.0)
                        .fill(color(if checked { AMBER } else { PAPER }))
                        .border_sides([1.0; 4], color(if checked { AMBER } else { MUTED }))
                        .child(glyph(&icons::TICK, 11.0, INK_ON_AMBER).opacity(if checked {
                            1.0
                        } else {
                            0.0
                        })),
                )
                .child(plain(overwrite_label, 12.5, 450.0, TEXT))
                .on_press(move |s: &mut State| s.set_hub_overwrite(!checked)),
        );
    }
    let enable_label = shared_word(
        "gui.skillsTools.hub.enable_label",
        "Enable right after installing",
    );
    content = content.child(
        row()
            .key("hub-enable-row")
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
                    .child(plain(enable_label.clone(), 13.0, 600.0, TEXT))
                    .child(plain(
                        shared_word(
                            "gui.skillsTools.hub.enable_sub",
                            "Off leaves it installed but on the blocklist",
                        ),
                        12.0,
                        450.0,
                        FAINT,
                    )),
            )
            .child(st_switch(
                "hub-enable",
                state.hub_enable,
                &enable_label,
                None,
                true,
                |s: &mut State| {
                    let next = !s.hub_enable;
                    s.set_hub_enable(next);
                },
            )),
    );
    if let Some(error) = &state.hub_install_err {
        content = content.child(st_inline_err("hub-install-error", error.as_str()));
    }
    let body = col()
        .key("hub-install-body")
        .w_full()
        .max_h(dialog_body_max(layout))
        .scroll(ScrollSpec::default())
        .child(content)
        .scroll_bar_styled(overlay_bar());
    let footer = row()
        .w_full()
        .center_y()
        .gap(9.0)
        .padding(12.0)
        .px(18.0)
        .border_layout()
        .fill(color(ST_TRAY))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
        .child(
            plain(
                shared_word(
                    "gui.skillsTools.hub.foot_note",
                    "Files the suffix and size policy refuses are listed in the install result.",
                ),
                11.5,
                400.0,
                FAINT,
            )
            .grow(1.0)
            .min_w(0.0)
            .wrap_anywhere(),
        )
        .child(
            st_button(
                "hub-install-cancel",
                &shared_word("gui.skillsTools.hub.cancel", "Cancel"),
                StButtonStyle::Normal,
                false,
                true,
                None,
            )
            .on_press(State::close_hub_install),
        )
        .child({
            let install_label = shared_fill(
                "gui.skillsTools.hub.install_to",
                "Install to {scope}",
                &[("scope", &scope_name)],
            );
            let enabled = !blocked && !installing;
            let button = st_button(
                "hub-install-submit",
                &install_label,
                StButtonStyle::Primary,
                false,
                enabled,
                None,
            );
            if enabled {
                button.on_press(move |s: &mut State| {
                    let enable = s.hub_enable;
                    s.install_hub_skill(enable);
                })
            } else {
                button
            }
        });
    let card = skills_dialog_card(
        "hub-install-dialog",
        &title,
        layout,
        560.0,
        |s: &mut State| {
            if s.project_menu_open {
                s.close_project_picker();
            } else {
                s.close_hub_install();
            }
        },
    )
    .child(head)
    .child(body)
    .child(footer);
    Some(skills_veil("hub-install-veil", card))
}

pub(super) fn hub_detail_modal(state: &State, layout: Layout) -> Option<El> {
    if state.hub_detail_id.is_empty() {
        return None;
    }
    let detail = state.hub_detail.as_ref();
    let title = detail
        .map(|detail| detail.item.name.clone())
        .filter(|name| !name.is_empty())
        .unwrap_or_else(|| shared_word("gui.skillsTools.hub.detail_title", "Skill details"));
    let close = |s: &mut State| s.close_hub_detail();
    let card = skills_dialog_card("hub-detail-dialog", &title, layout, 560.0, close);
    let Some(detail) = detail else {
        let inner = ((layout.width - 32.0).min(560.0) - 38.0).max(0.0);
        let body = col()
            .key("hub-detail-loading")
            .w_full()
            .gap(14.0)
            .padding(16.0)
            .px(18.0)
            .role("status")
            .label(shared_word("gui.skillsTools.hub.loading", "Loading"))
            .child(st_wait_bar(inner * 0.46, 16.0))
            .child(st_wait_bar(inner * 0.88, 11.0))
            .child(st_wait_bar(inner * 0.72, 11.0));
        return Some(skills_veil("hub-detail-veil", card.child(body)));
    };
    let item = &detail.item;
    let copies = state.hub_copies_for(item);
    let mut where_parts: Vec<String> = Vec::new();
    if copies.global {
        where_parts.push(hub_scope_label(HubScope::Global));
    }
    if copies.project {
        where_parts.push(hub_scope_label(HubScope::Project));
    }
    let where_label = where_parts.join(" + ");
    let mut sub = row().gap(6.0).center_y().flex_wrap();
    if !item.category.is_empty() {
        sub = sub.child(st_pill(item.category.as_str(), PillTone::Hub));
    }
    if is_http_url(&item.source_url) {
        let url = item.source_url.clone();
        let source_text = if item.source.is_empty() {
            item.source_url.clone()
        } else {
            item.source.clone()
        };
        sub = sub.child(
            row()
                .key("hub-detail-source")
                .role("button")
                .label(source_text.clone())
                .focusable(true)
                .gap(4.0)
                .center_y()
                .px(2.0)
                .py(1.0)
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(plain(source_text, 12.0, 500.0, AMBER))
                .child(glyph(&icons::ARROW_UP_RIGHT, 12.0, AMBER))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.open_link(&url, tx);
                }),
        );
    } else if !item.source.is_empty() {
        sub = sub.child(plain(item.source.as_str(), 12.0, 400.0, MUTED));
    } else if !item.source_url.is_empty() {
        sub = sub.child(plain(item.source_url.as_str(), 12.0, 400.0, MUTED));
    }
    if !item.license.is_empty() {
        sub = sub.child(plain("\u{b7}", 12.0, 400.0, MUTED)).child(plain(
            item.license.as_str(),
            12.0,
            400.0,
            MUTED,
        ));
    }
    let head = row()
        .w_full()
        .center_y()
        .gap(13.0)
        .padding(16.0)
        .px(18.0)
        .pb(14.0)
        .border_layout()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .child(st_tile(
            category_tone(item.category.as_str()),
            42.0,
            &icons::SPARKLES,
            20.0,
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(plain(item.name.as_str(), 15.5, 600.0, TEXT).truncate())
                .child(sub),
        )
        .child(
            st_icon_button(
                "hub-detail-close",
                &icons::CLOSE,
                &shared_word("gui.skillsTools.hub.close", "Close"),
                true,
            )
            .on_press(State::close_hub_detail),
        );
    let local_text = if where_label.is_empty() {
        shared_word("gui.skillsTools.hub.not_installed", "Not installed")
    } else {
        shared_fill(
            "gui.skillsTools.hub.installed",
            "Installed \u{b7} {scopes}",
            &[("scopes", &where_label)],
        )
    };
    let fact_pair = |key: &str, label_text: &str, value: El| -> [El; 2] {
        [
            plain(label_text, 12.5, 400.0, FAINT).key(key),
            value.min_w(0.0).wrap_anywhere(),
        ]
    };
    let mut facts = el()
        .key("hub-detail-facts")
        .w_full()
        .grid_columns(&[
            rune::GridTrack::max_content(),
            rune::GridTrack::new(0.0, 1.0),
        ])
        .gaps(8.0, 14.0)
        .items_baseline()
        .pt(10.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    for pair in [
        fact_pair(
            "hub-fact-score",
            &shared_word("gui.skillsTools.hub.fact_score_label", "Quality score"),
            plain_mono(format!("{:.2}", item.quality_score), 12.5, 400.0, TEXT),
        ),
        fact_pair(
            "hub-fact-installs",
            &shared_word("gui.skillsTools.hub.fact_installs", "Installs"),
            plain_mono(item.install_count.to_string(), 12.5, 400.0, TEXT),
        ),
        fact_pair(
            "hub-fact-stars",
            &shared_word("gui.skillsTools.hub.fact_stars", "GitHub stars"),
            plain_mono(item.github_star.to_string(), 12.5, 400.0, TEXT),
        ),
        fact_pair(
            "hub-fact-tokens",
            &shared_word("gui.skillsTools.hub.fact_tokens", "Body tokens"),
            plain_mono(
                shared_fill(
                    "gui.skillsTools.hub.unit_tokens",
                    "{tokens} tokens",
                    &[("tokens", &detail.body_tokens.to_string())],
                ),
                12.5,
                400.0,
                TEXT,
            ),
        ),
        fact_pair(
            "hub-fact-local",
            &shared_word("gui.skillsTools.hub.fact_local", "On this machine"),
            plain(local_text, 12.5, 400.0, TEXT),
        ),
    ] {
        for part in pair {
            facts = facts.child(part);
        }
    }
    let subscore = |key: &str, label_text: &str, value: i64| -> El {
        let fraction = (value.max(0) as f32 / 10.0).clamp(0.0, 1.0);
        el().key(key)
            .w_full()
            .grid_columns(&[
                rune::GridTrack::fixed(74.0),
                rune::GridTrack::new(0.0, 1.0),
                rune::GridTrack::fixed(30.0),
            ])
            .gap(10.0)
            .items_center()
            .child(plain(label_text, 12.0, 400.0, MUTED))
            .child(
                row()
                    .w_full()
                    .min_w(0.0)
                    .h(7.0)
                    .radius(3.5)
                    .fill(color(RAISED))
                    .child(el().w_frac(fraction).h_full().radius(3.5).fill(color(MOSS))),
            )
            .child(plain_mono(format!("{value}/10"), 12.0, 400.0, MUTED))
    };
    let subscores = col()
        .w_full()
        .gap(0.0)
        .child(
            plain(
                shared_word("gui.skillsTools.hub.subscores", "Quality breakdown"),
                12.5,
                600.0,
                TEXT,
            )
            .mb(8.0),
        )
        .child(
            col()
                .w_full()
                .gap(7.0)
                .child(subscore(
                    "hub-sub-utility",
                    &shared_word("gui.skillsTools.hub.sub_utility", "Utility"),
                    detail.subscores.utility,
                ))
                .child(subscore(
                    "hub-sub-robustness",
                    &shared_word("gui.skillsTools.hub.sub_robustness", "Robustness"),
                    detail.subscores.robustness,
                ))
                .child(subscore(
                    "hub-sub-safety",
                    &shared_word("gui.skillsTools.hub.sub_safety", "Safety"),
                    detail.subscores.safety,
                )),
        );
    let mut content = col().w_full().gap(14.0).padding(16.0).px(18.0);

    if !item.description.is_empty() {
        content = content.child(
            plain(item.description.as_str(), 13.0, 400.0, MUTED)
                .font(TextStyle::new(13.0, 400.0).lh(20.8))
                .wrap_anywhere(),
        );
    }
    content = content.child(facts).child(subscores);
    if !detail.files.is_empty() {
        let mut tags = row().w_full().gap(6.0).flex_wrap();
        for file in &detail.files {
            tags = tags.child(
                row()
                    .px(9.0)
                    .py(3.0)
                    .radius(7.0)
                    .fill(color(ST_TRAY))
                    .border_sides([1.0; 4], color(RULE))
                    .child(plain_mono(file.clone(), 12.0, 400.0, MUTED)),
            );
        }
        content = content.child(
            col()
                .w_full()
                .gap(0.0)
                .child(
                    plain(
                        shared_word("gui.skillsTools.hub.files", "Files"),
                        12.5,
                        600.0,
                        TEXT,
                    )
                    .mb(8.0),
                )
                .child(tags),
        );
    }
    content = content.child(
        col()
            .key("hub-detail-md")
            .w_full()
            .padding(10.0)
            .px(12.0)
            .radius(10.0)
            .fill(color(ST_CMD_BG))
            .child(
                text(strip_frontmatter(&detail.skill_md).to_owned())
                    .font(TextStyle::new(12.0, 400.0).mono().lh(18.6))
                    .color(color(ST_CMD_FG))
                    .wrap_anywhere(),
            ),
    );
    let body = col()
        .key("hub-detail-body")
        .w_full()
        .max_h(dialog_body_max(layout))
        .scroll(ScrollSpec::default())
        .child(content)
        .scroll_bar_styled(overlay_bar());
    let foot_note = if where_label.is_empty() {
        shared_word(
            "gui.skillsTools.hub.detail_foot_new",
            "Not installed on this machine yet",
        )
    } else {
        shared_fill(
            "gui.skillsTools.hub.detail_foot_installed",
            "Installed in {scopes}",
            &[("scopes", &where_label)],
        )
    };
    let install_id = item.id.clone();
    let footer = row()
        .w_full()
        .center_y()
        .gap(9.0)
        .padding(12.0)
        .px(18.0)
        .border_layout()
        .fill(color(ST_TRAY))
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
        .child(
            plain(foot_note, 11.5, 400.0, FAINT)
                .grow(1.0)
                .min_w(0.0)
                .wrap_anywhere(),
        )
        .child(
            st_button(
                "hub-detail-close-button",
                &shared_word("gui.skillsTools.hub.close", "Close"),
                StButtonStyle::Normal,
                false,
                true,
                None,
            )
            .on_press(State::close_hub_detail),
        )
        .child(
            st_button(
                "hub-detail-install",
                &shared_word("gui.skillsTools.hub.install_ellipsis", "Install..."),
                StButtonStyle::Primary,
                false,
                true,
                Some(&icons::DOWNLOAD),
            )
            .on_press(move |s: &mut State| s.open_hub_install(&install_id, None)),
        );
    Some(skills_veil(
        "hub-detail-veil",
        card.child(head).child(body).child(footer),
    ))
}

pub(super) fn hub_remove_confirm_modal(state: &State, layout: Layout) -> Option<El> {
    let ask = state.hub_remove_ask.as_ref()?;
    let title = shared_fill(
        "gui.skillsTools.skills.uninstall_title",
        "Uninstall {name}?",
        &[("name", &ask.item.name)],
    );
    let body = if ask.copies.global && ask.copies.project {
        shared_word(
            "gui.skillsTools.hub.remove_body_both",
            "Removes both the Global and the Project copy from this machine.",
        )
    } else {
        let scope = if ask.copies.global {
            HubScope::Global
        } else {
            HubScope::Project
        };
        shared_fill(
            "gui.skillsTools.hub.remove_body_one",
            "Removes the {scope} copy from this machine.",
            &[("scope", &hub_scope_label(scope))],
        )
    };
    let card = skills_dialog_card(
        "hub-remove-confirm",
        &title,
        layout,
        460.0,
        |s: &mut State| s.cancel_remove_hub_skill(),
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
                    "hub-remove-cancel",
                    &shared_word("gui.skillsTools.hub.cancel", "Cancel"),
                    StButtonStyle::Normal,
                    false,
                    !state.hub_remove_busy,
                    None,
                )
                .on_press(State::cancel_remove_hub_skill),
            )
            .child(
                st_button(
                    "hub-remove-confirm-button",
                    &shared_word("gui.skillsTools.hub.remove", "Uninstall"),
                    StButtonStyle::Danger,
                    false,
                    !state.hub_remove_busy,
                    None,
                )
                .on_press(State::confirm_remove_hub_skill),
            ),
    );
    Some(skills_veil("hub-remove-confirm-veil", card))
}

pub(super) fn hub_body(state: &State, width: f32, window_width: f32) -> El {
    let wrapped = window_width <= 720.0;
    col()
        .key("hub-pane")
        .w_full()
        .gap(18.0)
        .child(routing_box(state, width, wrapped))
        .child(hub_shelf(state, width, window_width))
}
