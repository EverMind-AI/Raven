//! The settings dialog's model providers and roles pages, their pickers,
//! and the overlays they raise.

use super::*;

pub(super) const PICKER_FOLD: usize = 6;

pub(super) fn model_short(id: &str) -> String {
    id.rsplit('/').next().unwrap_or(id).to_owned()
}

pub(super) fn provider_model_label(provider: &ProviderModels, model: &str) -> String {
    provider
        .model_labels
        .get(model)
        .map(|facts| facts.label.trim())
        .filter(|label| !label.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| model_short(model))
}

pub(super) fn picker_column(
    provider: &ProviderModels,
    kind: &str,
    current: Option<&str>,
) -> Vec<String> {
    let source: Vec<String> = if !provider.configured_models.is_empty() {
        provider.configured_models.clone()
    } else if kind == "text" {
        provider.models.clone()
    } else {
        Vec::new()
    };
    let mut rows: Vec<String> = source
        .into_iter()
        .filter(|model| model_kind_of(provider, model) == kind)
        .collect();
    if let Some(current) = current.filter(|model| !model.is_empty())
        && !rows
            .iter()
            .any(|model| model_same(provider, model, current))
    {
        rows.insert(0, current.to_owned());
    }
    rows
}

pub(super) fn role_key(role: &str) -> &'static str {
    match role {
        "chat" => "gui.settings.roles.chat",
        "title" => "gui.settings.roles.title",
        "memllm" => "gui.settings.roles.memllm",
        "embedding" => "gui.settings.roles.embedding",
        "rerank" => "gui.settings.roles.rerank",
        "multimodal" => "gui.settings.roles.multimodal",
        "image" => "gui.settings.roles.image",
        "speech" => "gui.settings.roles.speech",
        "video" => "gui.settings.roles.video",
        _ => "gui.settings.roles.chat",
    }
}

pub(super) fn role_use_key(role: &str) -> &'static str {
    match role {
        "chat" => "gui.settings.roles.chat_use",
        "title" => "gui.settings.roles.title_use",
        "memllm" => "gui.settings.roles.memllm_use",
        "embedding" => "gui.settings.roles.embedding_use",
        "rerank" => "gui.settings.roles.rerank_use",
        "multimodal" => "gui.settings.roles.multimodal_use",
        "image" => "gui.settings.roles.image_use",
        "speech" => "gui.settings.roles.speech_use",
        "video" => "gui.settings.roles.video_use",
        _ => "gui.settings.roles.chat_use",
    }
}

pub(super) fn current_chat_pair(state: &State) -> Option<RoleValue> {
    if let Some((model, provider)) = state.draft.as_ref().and_then(|draft| draft.model.clone()) {
        return Some(RoleValue { model, provider });
    }
    let options = state.models.as_ref()?;
    if options.model.is_empty() || options.provider.is_empty() {
        return None;
    }
    Some(RoleValue {
        model: options.model.clone(),
        provider: options.provider.clone(),
    })
}

pub(super) fn effort_word(value: &str) -> String {
    let (key, fallback) = match value {
        "minimal" => ("gui.settings.roles.effort_minimal", "Minimal"),
        "low" => ("gui.settings.roles.effort_low", "Low"),
        "medium" => ("gui.settings.roles.effort_medium", "Medium"),
        "high" => ("gui.settings.roles.effort_high", "High"),
        _ => ("gui.settings.roles.effort_default", "Provider default"),
    };
    shared_word(key, fallback)
}

pub(super) fn picker_panel(state: &State, role: Option<&str>) -> El {
    let providers: Vec<&ProviderModels> = if let Some(role) = role {
        role_providers(state, role)
    } else {
        let all: Vec<&ProviderModels> = state
            .models
            .as_ref()
            .map(|options| options.providers.iter().collect())
            .unwrap_or_default();
        all.into_iter().filter(|p| p.authenticated).collect()
    };
    let kind: &'static str = role.map(role_kind).unwrap_or("text");
    let current_role = role;
    let current_pair: Option<RoleValue> = if let Some(role) = role {
        role_value(state, role).or_else(|| {
            role_follows_chat(state, role)
                .then(|| role_value(state, "chat"))
                .flatten()
        })
    } else {
        current_chat_pair(state)
    };
    let columns: Vec<Vec<String>> = providers
        .iter()
        .map(|provider| {
            let pinned = current_pair.as_ref().and_then(|pair| {
                if !pair.model.is_empty()
                    && (pair.provider == provider.slug
                        || (pair.provider.is_empty() && provider.is_current))
                {
                    Some(pair.model.as_str())
                } else {
                    None
                }
            });
            picker_column(provider, kind, pinned)
        })
        .collect();
    let search_edit = if role.is_some() {
        &state.role_search
    } else {
        &state.model_search
    };
    let query = search_edit.text.trim().to_lowercase();
    let raw_query = search_edit.text.trim().to_owned();
    let hits: Vec<Vec<String>> = providers
        .iter()
        .zip(&columns)
        .map(|(provider, column)| {
            if query.is_empty() {
                return column.clone();
            }
            column
                .iter()
                .filter(|model| {
                    provider_model_label(provider, model)
                        .to_lowercase()
                        .contains(&query)
                        || model_short(model).to_lowercase().contains(&query)
                })
                .cloned()
                .collect()
        })
        .collect();
    let any_hit = hits.iter().any(|rows| !rows.is_empty());
    let first_hit = providers
        .iter()
        .zip(&hits)
        .find(|(_, rows)| !rows.is_empty())
        .map(|(provider, rows)| (rows[0].clone(), provider.slug.clone()));
    let exact = !query.is_empty()
        && providers.iter().zip(&columns).any(|(_, column)| {
            column
                .iter()
                .any(|model| model_short(model).to_lowercase() == query)
        });
    let typed_to: Option<usize> = current_pair
        .as_ref()
        .and_then(|pair| {
            providers.iter().enumerate().find_map(|(index, provider)| {
                (provider.slug == pair.provider
                    && columns[index]
                        .iter()
                        .any(|model| model_same(provider, model, &pair.model)))
                .then_some(index)
            })
        })
        .or_else(|| {
            current_pair.as_ref().and_then(|pair| {
                providers.iter().enumerate().find_map(|(index, provider)| {
                    columns[index]
                        .iter()
                        .any(|model| model_same(provider, model, &pair.model))
                        .then_some(index)
                })
            })
        })
        .or_else(|| (!providers.is_empty()).then_some(0));
    let owner_slug: Option<String> = current_pair.as_ref().and_then(|pair| {
        if providers
            .iter()
            .any(|provider| provider.slug == pair.provider)
        {
            return Some(pair.provider.clone());
        }
        providers
            .iter()
            .zip(&columns)
            .find(|(provider, column)| {
                column
                    .iter()
                    .any(|model| model_same(provider, model, &pair.model))
            })
            .map(|(provider, _)| provider.slug.clone())
    });
    let ticked = |provider: &ProviderModels, model: &str| -> bool {
        current_pair.as_ref().is_some_and(|pair| {
            !pair.model.is_empty()
                && model_same(provider, model, &pair.model)
                && owner_slug
                    .as_deref()
                    .is_none_or(|slug| slug == provider.slug)
        })
    };
    let role_title = role.map(role_display_name);
    let panel_title = role_title
        .clone()
        .unwrap_or_else(|| shared_word("gui.picker.title", "Model"));
    let search_placeholder = if typed_to.is_some() {
        shared_word(
            "gui.picker.search_or_type_ph",
            "Search or type a model ID...",
        )
    } else {
        shared_word("gui.picker.search_ph", "Search models...")
    };
    let role_mode = role.is_some();
    let role_owned = role.map(str::to_owned);
    let mut find_row = row().w_full().center_y().gap(9.0).px(14.0).h(40.0);
    if let Some(title) = role_title.as_ref() {
        find_row = find_row.child(
            plain(title.clone(), 13.0, 600.0, TEXT)
                .key("model-slot")
                .shrink(),
        );
    }
    find_row = find_row.child(glyph(&icons::SEARCH, 14.0, FAINT));
    let search = text_input(search_edit, TextStyle::new(13.0, 450.0).lh(19.0))
        .key(if role_mode {
            "role-search"
        } else {
            "model-search"
        })
        .label(search_placeholder.clone())
        .grow(1.0)
        .min_w(0.0)
        .h(38.0)
        .px(0.0)
        .color(color(TEXT))
        .placeholder(search_placeholder, color(FAINT))
        .on_edit(move |s: &mut State| {
            if role_mode {
                &mut s.role_search
            } else {
                &mut s.model_search
            }
        })
        .on_submit({
            let first = first_hit.clone();
            let typed = typed_to.map(|index| providers[index].slug.clone());
            let exact_now = exact;
            let role_submit = role_owned.clone();
            move |s: &mut State, _| {
                let text = if role_submit.is_some() {
                    s.role_search.text.trim().to_owned()
                } else {
                    s.model_search.text.trim().to_owned()
                };
                if text.is_empty() {
                    return;
                }
                if let Some((model, slug)) = first.as_ref() {
                    if role_submit.is_some() {
                        s.pick_role(model, slug, false);
                    } else {
                        s.choose_model(model, slug);
                    }
                    return;
                }
                if let Some(slug) = typed.as_ref().filter(|_| !exact_now) {
                    if role_submit.is_some() {
                        s.pick_role(&text, slug, true);
                    } else {
                        s.choose_model_typed(&text, slug);
                    }
                }
            }
        });
    find_row = find_row.child(search);
    let mut panel = col()
        .key(if role_mode {
            "role-picker"
        } else {
            "model-picker"
        })
        .role("dialog")
        .label(panel_title)
        .gap(0.0)
        .radius(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&elevation(light_mode()))
        .transition(appear());
    panel = if role_mode {
        panel.w(340.0)
    } else {
        panel.w_full()
    };
    panel = panel.child(find_row.border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE_SOFT)));
    let mut models = col()
        .key(if role_mode {
            "role-model-list"
        } else {
            "model-list"
        })
        .w_full()
        .max_h(300.0)
        .scroll(ScrollSpec::default())
        .padding(6.0)
        .gap(2.0);
    if providers.is_empty() {
        models = models.child(
            row()
                .w_full()
                .px(10.0)
                .py(16.0)
                .center()
                .child(shared_plain(
                    "gui.picker.no_account",
                    "No model account yet - connect one in settings first",
                    12.5,
                    450.0,
                    FAINT,
                )),
        );
    }
    if role.is_none() && query.is_empty() && !providers.is_empty() {
        let recents: Vec<(&ProviderModels, String)> = state
            .model_recent
            .iter()
            .filter_map(|recent| {
                let index = providers
                    .iter()
                    .position(|provider| provider.slug == recent.provider)?;
                let provider = providers[index];
                let model = columns[index]
                    .iter()
                    .find(|model| model_same(provider, model, &recent.model))?
                    .clone();
                Some((provider, model))
            })
            .collect();
        if !recents.is_empty() {
            let mut group = col()
                .key("model-recent")
                .w_full()
                .gap(0.0)
                .pb(4.0)
                .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE_SOFT));
            group = group.child(row().w_full().px(10.0).pt(9.0).pb(3.0).child(shared_plain(
                "gui.picker.recent",
                "Recent",
                11.5,
                500.0,
                MUTED,
            )));
            for (provider, model) in recents {
                let model_id = model.clone();
                let slug = provider.slug.clone();
                let mark = ticked(provider, &model);
                let label_text = provider_model_label(provider, &model);
                let mut item = row()
                    .key(format!("model-recent-{}-{model}", provider.slug))
                    .role("radio")
                    .label(label_text.clone())
                    .help(model.clone())
                    .checked(mark)
                    .focusable(true)
                    .w_full()
                    .h(30.0)
                    .px(10.0)
                    .center_y()
                    .gap(8.0)
                    .radius(7.0)
                    .hover_fill(color(WASH))
                    .child(
                        plain(label_text, 13.0, 450.0, TEXT)
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    )
                    .child(plain(provider.name.clone(), 11.0, 450.0, FAINT));
                if mark {
                    item = item.child(plain("\u{2713}", 12.0, 600.0, GOLD));
                }
                group = group
                    .child(item.on_press(move |s: &mut State| s.choose_model(&model_id, &slug)));
            }
            models = models.child(group);
        }
    }
    for (index, provider) in providers.iter().enumerate() {
        let provider_rows = &hits[index];
        if !query.is_empty() && provider_rows.is_empty() {
            continue;
        }
        let mut group = col()
            .key(format!(
                "{}-{}-group",
                if role_mode { "role-model" } else { "model" },
                provider.slug
            ))
            .w_full()
            .gap(0.0);
        group = group.child(
            row()
                .w_full()
                .center_y()
                .gap(7.0)
                .px(10.0)
                .pt(9.0)
                .pb(3.0)
                .child(provider_mark(state, &provider.name, &provider.slug, 13.0))
                .child(
                    plain(provider.name.clone(), 11.5, 500.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(plain(provider_rows.len().to_string(), 11.0, 450.0, FAINT)),
        );
        let unfolded = state.model_picker_unfolded.contains(&provider.slug);
        let (shown, more): (Vec<String>, usize) =
            if !query.is_empty() || unfolded || provider_rows.len() <= PICKER_FOLD {
                (provider_rows.clone(), 0)
            } else {
                let mut head: Vec<String> =
                    provider_rows.iter().take(PICKER_FOLD).cloned().collect();
                if let Some(current) = current_pair.as_ref()
                    && let Some(current_model) = provider_rows
                        .iter()
                        .find(|model| model_same(provider, model, &current.model))
                    && !head
                        .iter()
                        .any(|model| model_same(provider, model, current_model))
                {
                    head.push(current_model.clone());
                }
                let more = provider_rows.len() - head.len();
                (head, more)
            };
        for model in shown {
            let model_id = model.clone();
            let slug = provider.slug.clone();
            let mark = ticked(provider, &model);
            let label_text = provider_model_label(provider, &model);
            let key = if let Some(role) = current_role {
                format!("role-model-{role}-{}-{model}", provider.slug)
            } else {
                format!("model-{}-{model}", provider.slug)
            };
            let mut item = row()
                .key(key)
                .role("radio")
                .label(label_text.clone())
                .help(model.clone())
                .checked(mark)
                .focusable(!state.roles_busy && !state.model_busy)
                .disabled(state.roles_busy || state.model_busy)
                .w_full()
                .h(30.0)
                .px(10.0)
                .center_y()
                .gap(8.0)
                .radius(7.0)
                .hover_fill(color(WASH))
                .child(
                    plain(label_text, 13.0, 450.0, TEXT)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                );
            if mark {
                item = item.child(plain("\u{2713}", 12.0, 600.0, GOLD));
            }
            let role_pick = current_role.map(str::to_owned);
            item = item.on_press(move |s: &mut State| {
                if let Some(role) = role_pick.as_deref() {
                    let _ = role;
                    s.pick_role(&model_id, &slug, false);
                } else {
                    s.choose_model(&model_id, &slug);
                }
            });
            group = group.child(item);
        }
        if more > 0 {
            let label_text = shared_fill(
                "gui.picker.show_all",
                "Show all {n}",
                &[("n", &provider_rows.len().to_string())],
            );
            let slug = provider.slug.clone();
            group = group.child(
                row()
                    .key(format!(
                        "{}-more-{slug}",
                        if role_mode { "role-model" } else { "model" }
                    ))
                    .role("button")
                    .label(label_text.clone())
                    .focusable(true)
                    .w_full()
                    .h(28.0)
                    .px(10.0)
                    .center_y()
                    .radius(7.0)
                    .hover_fill(color(WASH))
                    .child(plain(label_text, 12.0, 450.0, FAINT))
                    .on_press(move |s: &mut State| {
                        s.model_picker_unfolded.insert(slug.clone());
                    }),
            );
        }
        if query.is_empty() && provider_rows.is_empty() {
            let kind_label = shared_word(model_type_key(kind), model_type_fallback(kind));
            group = group.child(
                row()
                    .key(format!(
                        "{}-empty-{}",
                        if role_mode { "role-model" } else { "model" },
                        provider.slug
                    ))
                    .w_full()
                    .px(10.0)
                    .pb(6.0)
                    .child(shared_fill_plain(
                        "gui.picker.empty_kind",
                        "No {kind} model added here yet",
                        &[("kind", &kind_label)],
                        12.0,
                        450.0,
                        FAINT,
                    )),
            );
        }
        models = models.child(group);
    }
    if !query.is_empty() && !any_hit {
        models = models.child(
            row()
                .key("model-picker-empty")
                .w_full()
                .px(10.0)
                .py(6.0)
                .child(shared_plain(
                    "gui.picker.no_match",
                    "No matching model",
                    12.0,
                    450.0,
                    FAINT,
                )),
        );
    }
    if !raw_query.is_empty()
        && !exact
        && let Some(index) = typed_to
    {
        let provider = providers[index];
        let label_text = shared_fill("gui.model.pick_use", "Use {id}", &[("id", &raw_query)]);
        let add_text = shared_fill(
            "gui.model.pick_add_to",
            "Add to {name}",
            &[("name", &provider.name)],
        );
        let slug = provider.slug.clone();
        let model = raw_query.clone();
        let role_pick = current_role.map(str::to_owned);
        let key = if let Some(role) = current_role {
            format!("role-typed-{role}-{model}")
        } else {
            format!("model-typed-{model}")
        };
        models = models.child(
            row()
                .key(key)
                .role("button")
                .label(format!("{label_text} {add_text}"))
                .focusable(!state.roles_busy && !state.model_busy)
                .disabled(state.roles_busy || state.model_busy)
                .w_full()
                .h(32.0)
                .px(10.0)
                .center_y()
                .gap(8.0)
                .radius(7.0)
                .hover_fill(color(WASH))
                .child(
                    plain(label_text, 12.5, 500.0, GOLD)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(plain(add_text, 11.0, 450.0, FAINT))
                .on_press(move |s: &mut State| {
                    if role_pick.is_some() {
                        s.pick_role(&model, &slug, true);
                    } else {
                        s.choose_model_typed(&model, &slug);
                    }
                }),
        );
    }
    panel = panel.child(models.scroll_bar_styled(overlay_bar()));
    if role.is_none() {
        if !state.tier_options.is_empty() {
            let mut options = row().w_full().center_y().gap(6.0);
            for option in &state.tier_options {
                let id = option.id.clone();
                let selected = state.tier_mode.as_deref() == Some(option.id.as_str());
                let title = tier_label(option);
                options = options.child(
                    row()
                        .key(format!("tier-{}", option.id))
                        .role("button")
                        .label(title.clone())
                        .checked(selected)
                        .focusable(!state.session_options_busy)
                        .disabled(state.session_options_busy)
                        .h(26.0)
                        .px(9.0)
                        .center()
                        .radius(6.0)
                        .fill(if selected {
                            color(PAPER)
                        } else {
                            Color::TRANSPARENT
                        })
                        .hover_fill(color(WASH))
                        .child(plain(
                            title,
                            12.0,
                            if selected { 600.0 } else { 450.0 },
                            if selected { TEXT } else { MUTED },
                        ))
                        .on_press(move |s: &mut State| s.set_tier(&id)),
                );
            }
            panel = panel.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .px(12.0)
                    .py(6.0)
                    .border_sides([1.0, 0.0, 0.0, 0.0], color(SET_RULE_SOFT))
                    .child(shared_plain("gui.tier.mode", "Mode", 11.5, 450.0, FAINT).grow(1.0))
                    .child(options),
            );
        }
        if !state.effort_options.is_empty() {
            let mut options = row().w_full().center_y().gap(6.0).flex_wrap();
            let default_label = shared_word("gui.effort.default", "Default");
            options = options.child(
                row()
                    .key("effort-default")
                    .role("button")
                    .label(default_label.clone())
                    .checked(state.effort.is_none())
                    .focusable(!state.session_options_busy)
                    .disabled(state.session_options_busy)
                    .h(26.0)
                    .px(9.0)
                    .center()
                    .radius(6.0)
                    .fill(if state.effort.is_none() {
                        color(PAPER)
                    } else {
                        Color::TRANSPARENT
                    })
                    .hover_fill(color(WASH))
                    .child(plain(
                        default_label,
                        12.0,
                        if state.effort.is_none() { 600.0 } else { 450.0 },
                        if state.effort.is_none() { TEXT } else { MUTED },
                    ))
                    .on_press(|s: &mut State| s.set_effort(None)),
            );
            for option in &state.effort_options {
                let id = option.clone();
                let selected = state.effort.as_deref() == Some(option.as_str());
                let title = effort_label(option);
                options = options.child(
                    row()
                        .key(format!("effort-{option}"))
                        .role("button")
                        .label(title.clone())
                        .checked(selected)
                        .focusable(!state.session_options_busy)
                        .disabled(state.session_options_busy)
                        .h(26.0)
                        .px(9.0)
                        .center()
                        .radius(6.0)
                        .fill(if selected {
                            color(PAPER)
                        } else {
                            Color::TRANSPARENT
                        })
                        .hover_fill(color(WASH))
                        .child(plain(
                            title,
                            12.0,
                            if selected { 600.0 } else { 450.0 },
                            if selected { TEXT } else { MUTED },
                        ))
                        .on_press(move |s: &mut State| s.set_effort(Some(id.clone()))),
                );
            }
            panel = panel.child(
                col()
                    .w_full()
                    .gap(6.0)
                    .px(12.0)
                    .py(6.0)
                    .border_sides([1.0, 0.0, 0.0, 0.0], color(SET_RULE_SOFT))
                    .child(shared_plain(
                        "gui.effort.title",
                        "Reasoning effort",
                        11.5,
                        450.0,
                        FAINT,
                    ))
                    .child(options),
            );
        }
        let manage = shared_word("gui.picker.manage", "Manage models & accounts...");
        panel = panel.child(
            row()
                .key("model-picker-foot")
                .w_full()
                .px(12.0)
                .py(7.0)
                .border_sides([1.0, 0.0, 0.0, 0.0], color(SET_RULE_SOFT))
                .child(
                    row()
                        .key("model-picker-manage")
                        .role("button")
                        .label(manage.clone())
                        .focusable(true)
                        .px(2.0)
                        .py(1.0)
                        .radius(4.0)
                        .hover_fill(color(WASH))
                        .child(plain(manage, 11.5, 550.0, GOLD))
                        .on_press(|s: &mut State| {
                            s.model_picker_open = false;
                            s.show_settings_tab(SettingsTab::Providers);
                        }),
                ),
        );
    }
    panel
}

pub(super) fn model_picker(state: &State) -> El {
    picker_panel(state, None)
}

pub(super) fn role_picker(state: &State, role: &str) -> El {
    picker_panel(state, Some(role))
}

pub(super) fn chat_params_disc(state: &State) -> El {
    let open = state.chat_params_open;
    let effort = chat_effort(state);
    let (unbounded, iters) = chat_iter_cap(state);
    let pin = chat_context_pin(state);
    let label = shared_word("gui.settings.roles.params", "Parameters");
    let mut disc = row()
        .key("chat-params-toggle")
        .role("button")
        .label(label.clone())
        .expanded(open)
        .focusable(true)
        .center_y()
        .gap(6.0)
        .h(26.0)
        .px(4.0)
        .radius(6.0)
        .hover_fill(color(RAISED))
        .child(glyph(
            if open {
                &icons::CHEVRON_DOWN
            } else {
                &icons::CHEVRON_RIGHT
            },
            11.0,
            MUTED,
        ))
        .child(plain(label, 13.0, 450.0, MUTED));
    if !open {
        let effort_text = effort_word(&effort);
        let iters_text = if unbounded {
            shared_word("gui.settings.roles.iterations_unbounded", "No cap")
        } else {
            shared_fill(
                "gui.settings.roles.sum_iters_n",
                "{n}",
                &[("n", &iters.to_string())],
            )
        };
        let ctx_text = match pin {
            Some(pin) => format!("{} tok", format_token_count(pin)),
            None => shared_word("gui.settings.roles.sum_ctx_auto", "Auto"),
        };
        let parts: [(&str, &str, String); 3] = [
            ("gui.settings.roles.sum_effort", "Effort", effort_text),
            ("gui.settings.roles.sum_iters", "Tool calls", iters_text),
            ("gui.settings.roles.sum_ctx", "Context", ctx_text),
        ];
        let mut summary = row().center_y().gap(0.0).min_w(0.0).shrink();
        for (index, (key, fallback, value)) in parts.into_iter().enumerate() {
            if index > 0 {
                summary = summary.child(plain("\u{b7}", 11.5, 450.0, FAINT).px(3.0));
            }
            summary = summary.child(
                row()
                    .center_y()
                    .gap(3.0)
                    .shrink()
                    .min_w(0.0)
                    .child(
                        shared_plain(key, fallback, 11.5, 400.0, FAINT)
                            .shrink()
                            .truncate(),
                    )
                    .child(plain(value, 11.5, 450.0, TEXT).shrink().truncate()),
            );
        }
        disc = disc.child(summary);
    }
    disc.on_press(State::toggle_chat_params)
}

pub(super) fn chat_params(state: &State) -> El {
    let effort = chat_effort(state);
    let (unbounded, iters) = chat_iter_cap(state);
    let pin = chat_context_pin(state);
    let window = state.model_window();
    let busy = state.roles_busy;
    let mut panel = col()
        .key("chat-params")
        .w_full()
        .padding(12.0)
        .gap(10.0)
        .radius(8.0)
        .fill(color(BASE))
        .border_sides([1.0; 4], color(RULE));
    let mut effort_row = row().w_full().center_y().gap(8.0).child(
        shared_plain(
            "gui.settings.roles.effort",
            "Reasoning effort",
            12.5,
            600.0,
            TEXT,
        )
        .w(150.0),
    );
    let mut seg = row()
        .h(28.0)
        .radius(7.0)
        .border_sides([1.0; 4], color(RULE))
        .fill(color(PANEL));
    for (id, key, fallback, key_suffix) in [
        (
            "",
            "gui.settings.roles.effort_default",
            "Provider default",
            "default",
        ),
        (
            "minimal",
            "gui.settings.roles.effort_minimal",
            "Minimal",
            "minimal",
        ),
        ("low", "gui.settings.roles.effort_low", "Low", "low"),
        (
            "medium",
            "gui.settings.roles.effort_medium",
            "Medium",
            "medium",
        ),
        ("high", "gui.settings.roles.effort_high", "High", "high"),
    ] {
        let selected = effort == id;
        let title = shared_word(key, fallback);
        let value = (!id.is_empty()).then(|| id.to_owned());
        seg = seg.child(
            row()
                .key(format!("chat-effort-{key_suffix}"))
                .role("button")
                .label(title.clone())
                .checked(selected)
                .focusable(!busy)
                .disabled(busy)
                .h(26.0)
                .px(10.0)
                .center()
                .radius(6.0)
                .fill(if selected {
                    color(RAISED)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(WASH))
                .child(plain(
                    title,
                    12.0,
                    if selected { 600.0 } else { 450.0 },
                    if selected { TEXT } else { MUTED },
                ))
                .on_press(move |s: &mut State| s.set_chat_effort(value.as_deref())),
        );
    }
    effort_row = effort_row.child(seg);
    panel = panel.child(effort_row);
    let times_unit = shared_word("gui.settings.roles.times", "times");
    if unbounded {
        panel = panel.child(
            row()
                .key("chat-iters-unbounded")
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    shared_plain(
                        "gui.settings.roles.iterations",
                        "Tool iteration cap",
                        12.5,
                        600.0,
                        TEXT,
                    )
                    .w(150.0),
                )
                .child(shared_plain(
                    "gui.settings.roles.iterations_unbounded",
                    "No cap",
                    12.5,
                    550.0,
                    MUTED,
                )),
        );
        panel = panel.child(
            shared_plain(
                "gui.settings.roles.iterations_unbounded_note",
                "Edit maxToolIterations in config.json to set a cap",
                13.0,
                400.0,
                FAINT,
            )
            .wrap_anywhere(),
        );
    } else {
        let dec_title = shared_word("gui.settings.less", "Less");
        let inc_title = shared_word("gui.settings.more", "More");
        let stepper = row()
            .h(28.0)
            .center_y()
            .radius(7.0)
            .border_sides([1.0; 4], color(RULE))
            .child(
                row()
                    .key("chat-iters-dec")
                    .role("button")
                    .label(dec_title)
                    .focusable(!busy)
                    .disabled(busy)
                    .w(28.0)
                    .h(26.0)
                    .center()
                    .fill(color(RAISED))
                    .child(plain("\u{2212}", 14.0, 500.0, TEXT))
                    .on_press(|s: &mut State| s.bump_chat_iterations(-1)),
            )
            .child(
                row()
                    .key("chat-iters-value")
                    .h(26.0)
                    .min_w(58.0)
                    .px(8.0)
                    .center()
                    .child(
                        plain(format!("{iters} {times_unit}"), 12.5, 500.0, TEXT)
                            .font(TextStyle::new(12.5, 500.0).mono().lh(18.0)),
                    ),
            )
            .child(
                row()
                    .key("chat-iters-inc")
                    .role("button")
                    .label(inc_title)
                    .focusable(!busy)
                    .disabled(busy)
                    .w(28.0)
                    .h(26.0)
                    .center()
                    .fill(color(RAISED))
                    .child(plain("+", 14.0, 500.0, TEXT))
                    .on_press(|s: &mut State| s.bump_chat_iterations(1)),
            );
        panel = panel.child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    shared_plain(
                        "gui.settings.roles.iterations",
                        "Tool iteration cap",
                        12.5,
                        600.0,
                        TEXT,
                    )
                    .w(150.0),
                )
                .child(stepper),
        );
    }
    let mut context_row = row().w_full().center_y().gap(8.0).child(
        shared_plain(
            "gui.settings.roles.ctx",
            "Context window",
            12.5,
            600.0,
            TEXT,
        )
        .w(150.0),
    );
    let mut controls = row().center_y().gap(8.0).flex_wrap().grow(1.0).min_w(0.0);
    let pending = pin.is_none() && state.chat_ctx_pending;
    let fixed_title = shared_word("gui.settings.roles.ctx_fixed", "Fixed at");
    if pin.is_some() || pending {
        let input = text_input(
            &state.role_context_input,
            TextStyle::new(12.5, 450.0).lh(18.0),
        )
        .key("chat-context-input")
        .label(fixed_title)
        .w(110.0)
        .h(30.0)
        .px(8.0)
        .radius(6.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .disabled(busy)
        .on_edit(|s: &mut State| &mut s.role_context_input)
        .on_submit(|s: &mut State, _| s.pin_chat_context())
        .on_focus_lost(move |s: &mut State, _| {
            if pending {
                if s.role_context_input.text.trim().is_empty() {
                    s.chat_ctx_pending = false;
                } else {
                    s.pin_chat_context();
                }
            } else {
                s.pin_chat_context();
            }
        });
        controls = controls.child(input);
        controls = controls.child(plain("tok", 12.5, 450.0, MUTED));
    } else {
        let text = match window {
            Some(window) => format!("{} tok", format_token_count(window)),
            None => shared_word("gui.settings.roles.ctx_unknown", "Unknown for this model"),
        };
        controls = controls.child(
            row()
                .key("chat-context-value")
                .child(plain(text, 12.5, 450.0, MUTED)),
        );
    }
    let mut modes = row()
        .h(28.0)
        .radius(7.0)
        .border_sides([1.0; 4], color(RULE))
        .fill(color(PANEL));
    for (id, key, fallback) in [
        ("auto", "gui.settings.roles.ctx_auto", "Follow the model"),
        ("pin", "gui.settings.roles.ctx_pin", "Fixed"),
    ] {
        let selected = if id == "auto" {
            pin.is_none()
        } else {
            pin.is_some()
        };
        let title = shared_word(key, fallback);
        let id_owned = id.to_owned();
        modes = modes.child(
            row()
                .key(format!("chat-context-{id}"))
                .role("button")
                .label(title.clone())
                .checked(selected)
                .focusable(!busy)
                .disabled(busy)
                .h(26.0)
                .px(10.0)
                .center()
                .radius(6.0)
                .fill(if selected {
                    color(RAISED)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(WASH))
                .child(plain(
                    title,
                    12.0,
                    if selected { 600.0 } else { 450.0 },
                    if selected { TEXT } else { MUTED },
                ))
                .on_press(move |s: &mut State| s.pick_chat_context_mode(&id_owned)),
        );
    }
    controls = controls.child(modes);
    context_row = context_row.child(controls);
    panel = panel.child(context_row);
    if let (Some(pin), Some(window)) = (pin, window)
        && pin > window
    {
        panel = panel.child(shared_fill_plain(
            "gui.settings.roles.ctx_over",
            "Above this model's {n}",
            &[("n", &format_token_count(window))],
            11.5,
            500.0,
            CLAY,
        ));
    }
    panel
}

pub(super) fn role_label(state: &State, role: &str) -> El {
    let mut title_row = row().center_y().gap(7.0).child(shared_plain(
        role_key(role),
        role_name(role),
        14.0,
        600.0,
        TEXT,
    ));
    if role_optional(role)
        && !(state.onboard_open && state.onboard_step == 3 && role == "embedding")
    {
        title_row = title_row.child(
            plain(
                shared_word("gui.settings.roles.optional", "Optional"),
                11.0,
                600.0,
                MUTED,
            )
            .key(format!("role-optional-{role}"))
            .px(5.0)
            .py(1.0)
            .radius(4.0)
            .fill(color(RAISED)),
        );
    }
    let mut left = col().grow(1.0).min_w(0.0).gap(2.0).child(title_row).child(
        shared_plain(role_use_key(role), role_use(role), 12.5, 450.0, FAINT).wrap_anywhere(),
    );
    if role == "chat" {
        left = left.child(chat_params_disc(state));
    }
    left
}

pub(super) fn role_control(state: &State, role: &str, value: Option<&RoleValue>) -> El {
    let name = role_display_name(role);
    if let Some(lock) = role_locked(state, role) {
        let (key, fallback) = if lock == "env" {
            (
                "gui.settings.roles.locked_env",
                "Set by exported EVEROS_* variables, which outrank anything saved here",
            )
        } else {
            (
                "gui.settings.roles.locked_foreign",
                "This EverOS install is yours to manage, so Raven reads its config and does not write it",
            )
        };
        let mut pill = row()
            .key(format!("role-locked-{role}"))
            .w(320.0)
            .h(30.0)
            .px(10.0)
            .center_y()
            .gap(7.0)
            .radius(8.0)
            .border_sides([1.0; 4], color(RULE))
            .help(shared_word(key, fallback))
            .label(dashed(
                &name,
                match value {
                    Some(value) => value.model.as_str(),
                    None => "Not set",
                },
            ));
        if let Some(value) = value {
            pill = pill
                .child(
                    plain(value.model.clone(), 13.0, 600.0, MUTED)
                        .font(TextStyle::new(13.0, 600.0).mono().lh(18.0))
                        .truncate(),
                )
                .child(
                    plain(
                        role_provider_name(state, &value.provider),
                        12.0,
                        400.0,
                        FAINT,
                    )
                    .max_w(130.0)
                    .truncate(),
                );
        } else {
            pill = pill.child(shared_plain(
                "gui.settings.roles.unset",
                "Not set",
                13.0,
                400.0,
                MUTED,
            ));
        }
        return pill;
    }
    if role_everos_missing(state, role) {
        let note = state
            .everos_roles
            .as_ref()
            .and_then(|roles| roles.note.clone())
            .unwrap_or_default();
        let text = shared_word(
            "gui.settings.roles.everos_missing",
            "The EverOS memory plugin isn't installed",
        );
        let mut pill = row()
            .key(format!("role-everos-missing-{role}"))
            .w(320.0)
            .h(30.0)
            .px(10.0)
            .center_y()
            .radius(8.0)
            .border_sides([1.0; 4], color(RULE))
            .child(plain(text.clone(), 13.0, 450.0, MUTED).truncate());
        if !note.is_empty() {
            pill = pill.help(note);
        }
        return pill.label(shared_fill(
            "gui.settings.roles.everos_missing",
            "The EverOS memory plugin isn't installed",
            &[],
        ));
    }
    let providers = role_providers(state, role);
    if providers.is_empty() && value.is_none() {
        let any_on = state.models.as_ref().is_some_and(|options| {
            options
                .providers
                .iter()
                .any(|provider| provider.authenticated)
        });
        let (key, fallback) = if !any_on {
            ("gui.settings.roles.no_provider", "Connect a provider first")
        } else if role_media_kind(role).is_some() {
            (
                "gui.settings.roles.connect_openrouter",
                "Connect OpenRouter",
            )
        } else if role_everos_section(role).is_some() {
            (
                "gui.settings.roles.no_vendor_for_role",
                "No connected vendor has a rerank API EverOS can call",
            )
        } else {
            ("gui.settings.roles.no_provider", "Connect a provider first")
        };
        let label = shared_word(key, fallback);
        let role_owned = role.to_owned();
        return row()
            .key(format!("role-connect-wrap-{role}"))
            .w(320.0)
            .h(30.0)
            .center_y()
            .radius(8.0)
            .border_sides([1.0; 4], color(RULE))
            .child(
                row()
                    .key(format!("role-connect-{role}"))
                    .w_full()
                    .min_w(0.0)
                    .role("button")
                    .label(label.clone())
                    .focusable(!state.roles_busy)
                    .disabled(state.roles_busy)
                    .h(28.0)
                    .px(10.0)
                    .center_y()
                    .gap(6.0)
                    .grow(1.0)
                    .child(
                        shared_plain(key, fallback, 13.0, 450.0, MUTED)
                            .grow(1.0)
                            .min_w(0.0)
                            .shrink()
                            .truncate(),
                    )
                    .child(plain("\u{203a}", 12.0, 500.0, FAINT))
                    .on_press(move |s: &mut State| s.connect_role_provider(&role_owned)),
            );
    }
    let dim = value.is_none();
    let clearable = role_clearable(state, role);
    let change_title = shared_fill(
        "gui.settings.roles.change",
        "Change the {role} model",
        &[("role", &name)],
    );
    let mut pill = row()
        .key(format!("role-pill-wrap-{role}"))
        .w(320.0)
        .h(30.0)
        .px(10.0)
        .center_y()
        .gap(7.0)
        .radius(8.0)
        .fill(if dim {
            Color::TRANSPARENT
        } else {
            color(PAPER)
        })
        .border_sides([1.0; 4], color(RULE))
        .child({
            let role_pick = role.to_owned();
            row()
                .key(format!("role-pill-{role}"))
                .role("button")
                .label(change_title)
                .focusable(!state.roles_busy)
                .disabled(state.roles_busy)
                .grow(1.0)
                .min_w(0.0)
                .h(28.0)
                .center_y()
                .gap(7.0)
                .child(if let Some(value) = value {
                    plain(
                        value.model.clone(),
                        13.0,
                        if dim { 400.0 } else { 600.0 },
                        if dim { MUTED } else { TEXT },
                    )
                    .font(TextStyle::new(13.0, 600.0).mono().lh(18.0))
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate()
                } else {
                    let (key, fallback) = if role_follows_chat(state, role) {
                        ("gui.settings.roles.follows_chat", "Follows the chat model")
                    } else {
                        ("gui.settings.roles.unset", "Not set")
                    };
                    shared_plain(key, fallback, 13.0, 400.0, MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate()
                })
                .child(if let Some(value) = value {
                    plain(
                        role_provider_name(state, &value.provider),
                        12.0,
                        400.0,
                        FAINT,
                    )
                    .max_w(130.0)
                    .truncate()
                } else {
                    el()
                })
                .child(plain("\u{2304}", 11.0, 500.0, FAINT))
                .on_press(move |s: &mut State| s.open_role_picker(&role_pick))
        });
    if clearable {
        let role_clear = role.to_owned();
        let clear_title = shared_fill(
            "gui.settings.roles.clear",
            "Clear the {role} model",
            &[("role", &name)],
        );
        pill = pill.child(
            row()
                .key(format!("role-clear-{role}"))
                .role("button")
                .label(clear_title.clone())
                .help(clear_title)
                .focusable(!state.roles_busy)
                .disabled(state.roles_busy)
                .size(26.0, 26.0)
                .center()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(plain("\u{d7}", 14.0, 500.0, FAINT))
                .on_press(move |s: &mut State| s.clear_role(&role_clear)),
        );
    }
    pill
}

pub(super) fn role_row(state: &State, role: &str) -> El {
    let value = role_value(state, role);
    row()
        .key(format!("role-row-{role}"))
        .w_full()
        .center_y()
        .justify_between()
        .gap(12.0)
        .py(7.0)
        .child(role_label(state, role))
        .child(role_control(state, role, value.as_ref()))
}

pub(super) fn roles_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-roles-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(16.0)
        .gap(12.0)
        .fill(color(PANEL));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    if let Some(status) = &state.roles_status {
        panel = panel.child(
            row()
                .key("roles-error")
                .role("alert")
                .child(plain(status.clone(), 13.0, 500.0, CLAY).wrap_anywhere()),
        );
    }
    let mut list = col()
        .key("settings-roles")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(12.0);
    let groups: [(&str, &str, &[&str]); 3] = [
        (
            "gui.settings.roles.conversation_card",
            "Conversation and naming",
            &["chat", "title"],
        ),
        (
            "gui.settings.roles.memory_card",
            "Long-term memory",
            &["memllm", "embedding", "rerank"],
        ),
        (
            "gui.settings.roles.media_card",
            "Multimodal and media tools",
            &["multimodal", "image", "speech", "video"],
        ),
    ];
    for (title_key, fallback, roles) in groups {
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
            .child(shared_plain(title_key, fallback, 12.5, 650.0, GOLD));
        for role in visible {
            card = card.child(role_row(state, role));
            if role == "chat" && state.chat_params_open {
                card = card.child(chat_params(state));
            }
        }
        list = list.child(card);
    }
    panel.child(list.scroll_bar_styled(overlay_bar()))
}

pub(super) fn settings_overlays(state: &State) -> Vec<El> {
    let mut layer = Vec::new();
    if !state.settings_open || state.upgrade_card.is_some() {
        return layer;
    }
    match state.settings_tab {
        SettingsTab::Providers => {
            if state.prov_filt_open {
                layer.push(pop_overlay(provider_filter_menu(state)));
            }
            if state.provider_ovl_add
                && state.provider_ovl_menu_open
                && let Some(provider) = state.selected_provider()
            {
                layer.push(pop_overlay(provider_overlay_model_menu(state, &provider)));
            }
            if let Some(slug) = state.provider_candidates_for.as_deref()
                && let Some(provider) = state.models.as_ref().and_then(|options| {
                    options
                        .providers
                        .iter()
                        .find(|provider| provider.slug == slug)
                })
            {
                layer.push(pop_overlay(provider_sheet(state, provider)));
            }
        }
        SettingsTab::Model => {
            if let Some(role) = state.role_picker.clone() {
                layer.push(
                    el().key("role-picker-backdrop")
                        .absolute(0.0, 0.0)
                        .w_full()
                        .h_full()
                        .on_press(|s: &mut State| s.close_role_picker()),
                );
                layer.push(pop_overlay(role_picker(state, &role)).anchored(
                    format!("role-pill-{role}"),
                    rune::Side::Bottom,
                    rune::Align::End,
                    6.0,
                ));
            }
        }
        _ => {}
    }
    layer
}

pub(super) fn settings(state: &State) -> El {
    roles_page(state)
}

pub(super) fn provider_row(
    state: &State,
    provider: &ProviderModels,
    selected: bool,
    current: &str,
) -> El {
    let slug = provider.slug.clone();
    let mut item = row()
        .key(format!("provider-{}", provider.slug))
        .role("button")
        .label(provider.name.clone())
        .focusable(true)
        .h(34.0)
        .center_y()
        .gap(9.0)
        .px(9.0)
        .w_full()
        .radius(8.0)
        .fill(if selected {
            color(RAISED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(provider_mark(state, &provider.name, &provider.slug, 20.0))
        .child(
            plain(
                provider.name.clone(),
                14.0,
                if selected { 600.0 } else { 400.0 },
                TEXT,
            )
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
        );
    if current == provider.slug {
        item = item.child(
            plain(
                shared_word("gui.model.is_default", "Default"),
                11.0,
                500.0,
                GOLD,
            )
            .key(format!("provider-default-{}", provider.slug))
            .shrink()
            .px(6.0)
            .py(1.0)
            .radius(99.0)
            .border_sides([1.0; 4], color(RULE)),
        );
    }
    if provider.authenticated {
        item = item.child(
            el().key(format!("provider-dot-{}", provider.slug))
                .role("img")
                .label(shared_word("gui.settings.providers.connected", "Connected"))
                .size(7.0, 7.0)
                .radius(3.5)
                .fill(color(GREEN)),
        );
    }
    if selected {
        item = item.current(rune::Current::True);
    }
    item.on_press(move |s: &mut State| s.select_provider(&slug))
}

pub(super) fn provider_filter_menu(state: &State) -> El {
    let title = shared_word("gui.model.prov_filter_tip", "Filter providers");
    let mut panel = col()
        .key("provider-filter-menu")
        .role("menu")
        .label(title)
        .w(220.0)
        .padding(4.0)
        .gap(2.0)
        .radius(10.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&elevation(light_mode()));
    for filter in ProvFilter::ALL {
        let selected = state.prov_filt == filter;
        let row_el = row()
            .key(format!("provider-filter-{}", filter.id()))
            .role("menuitemradio")
            .label(shared_word(filter.key(), filter.fallback()))
            .checked(selected)
            .focusable(true)
            .h(30.0)
            .px(8.0)
            .center_y()
            .gap(6.0)
            .w_full()
            .radius(6.0)
            .fill(if selected {
                color(WASH)
            } else {
                Color::TRANSPARENT
            })
            .hover_fill(color(WASH))
            .child(el().size(14.0, 14.0).center().child(if selected {
                glyph(&icons::TICK, 12.0, GOLD)
            } else {
                el()
            }))
            .child(
                shared_plain(
                    filter.key(),
                    filter.fallback(),
                    12.5,
                    if selected { 600.0 } else { 450.0 },
                    if selected { TEXT } else { MUTED },
                )
                .grow(1.0),
            )
            .on_press(move |s: &mut State| {
                s.prov_filt = filter;
                s.prov_filt_open = false;
            });
        panel = panel.child(row_el);
    }
    panel.anchored(
        "provider-filter-toggle",
        rune::Side::Bottom,
        rune::Align::End,
        6.0,
    )
}

pub(super) fn probe_tone(probe: &ConnectProbe) -> &'static str {
    match probe.status.as_str() {
        "valid" => "ok",
        "no_probe_endpoint" | "key_unchecked" => "muted",
        _ => "warn",
    }
}

pub(super) fn probe_text(probe: &ConnectProbe) -> String {
    match probe.status.as_str() {
        "valid" => match probe.models_count.filter(|count| *count > 0) {
            Some(count) => shared_fill(
                "gui.settings.providers.probe_valid",
                "Verified \u{b7} {n} models",
                &[("n", &count.to_string())],
            ),
            None => shared_word("gui.settings.providers.probe_valid_plain", "Verified"),
        },
        "invalid_key" => shared_word(
            "gui.settings.providers.probe_invalid_saved",
            "The provider rejects the saved key",
        ),
        "no_credits" => shared_word(
            "gui.settings.providers.probe_no_credits",
            "The key works, but the account has no credit",
        ),
        "rate_limited" => shared_word(
            "gui.settings.providers.probe_rate_limited",
            "The key works, but is rate limited right now",
        ),
        "network_error" => shared_word(
            "gui.settings.providers.probe_unreachable",
            "Couldn't reach the service, saved anyway",
        ),
        "proxy_unreachable" => shared_word(
            "gui.settings.providers.probe_proxy",
            "The proxy this machine is set to use isn't reachable, saved anyway",
        ),
        "certificate_untrusted" => shared_word(
            "gui.settings.providers.probe_certificate",
            "This machine doesn't trust the service's certificate, saved anyway",
        ),
        "no_probe_endpoint" => shared_word(
            "gui.settings.providers.probe_no_endpoint",
            "This provider offers no way to check a key online, saved",
        ),
        "key_unchecked" => shared_word(
            "gui.settings.providers.probe_unchecked",
            "This provider's model list doesn't check keys, so the key can't be confirmed; saved",
        ),
        other => shared_fill(
            "gui.settings.providers.probe_unknown",
            "Couldn't verify ({status}), saved anyway",
            &[("status", other)],
        ),
    }
}

pub(super) fn probe_note(state: &State, slug: &str) -> Option<El> {
    let busy = state.provider_probe_busy.as_deref() == Some(slug);
    if busy {
        return Some(
            row()
                .key("provider-probe-note")
                .center_y()
                .gap(6.0)
                .child(shared_plain(
                    "gui.settings.providers.probe_checking",
                    "Testing\u{2026}",
                    12.5,
                    450.0,
                    MUTED,
                )),
        );
    }
    let probe = state.provider_probes.get(slug)?;
    let tone = probe_tone(probe);
    let ink = match tone {
        "ok" => GREEN,
        "muted" => MUTED,
        _ => CLAY,
    };
    let again = !matches!(
        probe.status.as_str(),
        "valid" | "no_probe_endpoint" | "key_unchecked"
    );
    let mut text = plain(probe_text(probe), 12.5, 450.0, ink).wrap_anywhere();
    if let Some(error) = probe.error.as_deref().filter(|error| !error.is_empty()) {
        text = text.help(error.to_owned());
    }
    let mut note = row()
        .key("provider-probe-note")
        .center_y()
        .gap(6.0)
        .child(text);
    if again {
        let title = shared_word("gui.settings.providers.probe_recheck", "Check again");
        let slug = slug.to_owned();
        note = note.child(
            row()
                .key("provider-probe-recheck")
                .role("button")
                .label(title.clone())
                .focusable(true)
                .px(4.0)
                .py(1.0)
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(plain(title, 12.0, 600.0, GOLD))
                .on_press(move |s: &mut State| s.recheck_provider(&slug)),
        );
    }
    Some(note)
}

pub(super) fn provider_state_line(state: &State, provider: &ProviderModels) -> El {
    let kind = provider_kind(provider);
    let rejected = state
        .provider_probes
        .get(&provider.slug)
        .is_some_and(|probe| probe.refused);
    let (key, fallback) = if provider.authenticated {
        if rejected {
            ("gui.settings.providers.key_rejected", "Key rejected")
        } else {
            ("gui.settings.providers.connected", "Connected")
        }
    } else if kind == "oauth" {
        ("gui.settings.providers.needs_auth", "Needs authorization")
    } else if kind == "local" {
        ("gui.settings.providers.needs_base", "Needs an address")
    } else {
        ("gui.settings.providers.needs_key", "Needs an API key")
    };
    let (ink, dot) = if provider.authenticated {
        (GREEN, GREEN)
    } else {
        (MUTED, FAINT)
    };
    row()
        .key("provider-state")
        .center_y()
        .gap(6.0)
        .pt(5.0)
        .child(el().size(6.0, 6.0).radius(3.0).fill(color(dot)))
        .child(shared_plain(key, fallback, 13.0, 450.0, ink))
}

pub(super) fn provider_key_link(url: String) -> El {
    let title = shared_word("gui.settings.get_key", "Get a key");
    row()
        .key("provider-key-link")
        .role("button")
        .label(title.clone())
        .focusable(true)
        .center_y()
        .gap(4.0)
        .px(2.0)
        .py(1.0)
        .radius(4.0)
        .hover_fill(color(WASH))
        .child(plain(title, 13.0, 400.0, GOLD))
        .child(glyph(&icons::LINK_SQUARE, 12.0, GOLD))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&url, tx))
}

pub(super) fn provider_base_input(state: &State, placeholder: &str) -> El {
    text_input(&state.provider_base, TextStyle::new(13.0, 450.0).lh(19.0))
        .key("provider-base")
        .label(shared_word(
            "gui.settings.providers.base",
            "Service address",
        ))
        .grow(1.0)
        .min_w(0.0)
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(placeholder.to_owned(), color(MUTED))
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_base)
}

pub(super) fn provider_address_section(
    state: &State,
    provider: &ProviderModels,
    label_key: &str,
    label_fallback: &str,
    sub_key: Option<(&str, &str)>,
    placeholder: &str,
) -> El {
    let mut input = provider_base_input(state, placeholder)
        .on_submit(|s: &mut State, _| s.commit_provider_base_field())
        .on_focus_lost(|s: &mut State, _| s.commit_provider_base_field());
    let mut input_row = row().w_full().center_y().gap(6.0);
    let shipped = provider.default_api_base.clone().unwrap_or_default();
    let stored = provider.api_base.clone().unwrap_or_default();
    let resettable = !shipped.is_empty() && !stored.is_empty() && stored != shipped;
    input = input.grow(1.0).min_w(0.0);
    input_row = input_row.child(field_shell(input));
    if resettable {
        input_row = input_row.child(act_st_button(
            "provider-base-reset",
            &shared_word("gui.settings.providers.base_reset", "Reset"),
            StButtonStyle::Ghost,
            true,
            !state.provider_busy,
            State::reset_provider_base,
        ));
    }
    let mut head =
        row()
            .center_y()
            .gap(8.0)
            .child(shared_plain(label_key, label_fallback, 14.0, 600.0, TEXT));
    if let Some((sub_key, sub_fallback)) = sub_key {
        head = head.child(shared_plain(sub_key, sub_fallback, 12.0, 400.0, FAINT));
    }
    col().w_full().pt(6.0).gap(8.0).child(head).child(input_row)
}

pub(super) fn provider_sec(
    label_key: &str,
    label_fallback: &str,
    sub: Option<(&str, &str)>,
    body: El,
) -> El {
    let mut head =
        row()
            .center_y()
            .gap(8.0)
            .child(shared_plain(label_key, label_fallback, 14.0, 600.0, TEXT));
    if let Some((sub_key, sub_fallback)) = sub {
        head = head.child(shared_plain(sub_key, sub_fallback, 12.0, 400.0, FAINT));
    }
    col().w_full().pt(4.0).gap(8.0).child(head).child(body)
}

pub(super) fn provider_head(state: &State, provider: &ProviderModels) -> El {
    let kind = provider_kind(provider);
    let key_url = provider
        .key_url
        .clone()
        .filter(|url| !url.trim().is_empty());
    let key_linked = kind != "oauth" && provider_takes_key(provider) && key_url.is_some();
    let link = if key_linked {
        None
    } else {
        provider
            .homepage
            .clone()
            .filter(|url| !url.trim().is_empty())
            .or(key_url)
    };
    let mut name = row()
        .center_y()
        .gap(7.0)
        .child(plain(provider.name.clone(), 16.0, 600.0, TEXT));
    if let Some(link) = link {
        let name_label = provider.name.clone();
        let title = shared_word("gui.settings.providers.vendor", "Provider");
        let _ = title;
        name = name.child(
            row()
                .key("provider-site-link")
                .role("button")
                .label(name_label)
                .focusable(true)
                .size(20.0, 20.0)
                .center()
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::EXTERNAL, 13.0, GOLD))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&link, tx)),
        );
    }
    row()
        .key("provider-head")
        .w_full()
        .gap(10.0)
        .child(provider_mark(state, &provider.name, &provider.slug, 30.0))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .child(name)
                .child(provider_state_line(state, provider)),
        )
}

pub(super) fn provider_connection(state: &State, provider: &ProviderModels) -> El {
    let kind = provider_kind(provider);
    let needs_key = provider_needs_key(provider);
    let takes_key = provider_takes_key(provider);
    let takes_base = provider_takes_base(provider);
    let endpoint_key = provider.auth_type == "endpoint" && takes_key;
    let base_place = if kind == "oauth" {
        None
    } else if !needs_key && takes_base {
        Some("above")
    } else if !takes_key {
        Some("alone")
    } else {
        None
    };
    let btn_label = if provider.authenticated {
        shared_word("gui.settings.update", "Update")
    } else {
        shared_word("gui.settings.providers.connect", "Connect")
    };
    let mut conn = col().w_full().gap(4.0);
    if kind == "oauth" {
        let mut account = row().w_full().center_y().gap(8.0).pt(4.0);
        if provider.authenticated {
            account = account.child(shared_plain(
                "gui.settings.providers.authorized",
                "Authorized",
                13.0,
                450.0,
                MUTED,
            ));
        }
        let auth_key = if provider.authenticated {
            "gui.settings.providers.reauth"
        } else {
            "gui.settings.providers.auth_browser"
        };
        let auth_fallback = if provider.authenticated {
            "Re-authorize"
        } else {
            "Authorize in browser"
        };
        account = account.child(act_st_button(
            "provider-oauth-start",
            &shared_word(auth_key, auth_fallback),
            if provider.authenticated {
                StButtonStyle::Ghost
            } else {
                StButtonStyle::Normal
            },
            true,
            !state.provider_busy,
            State::start_provider_oauth,
        ));
        if let Some(oauth) = state
            .provider_oauth
            .as_ref()
            .filter(|oauth| oauth.slug == provider.slug)
        {
            if oauth.expired {
                account = account.child(shared_plain(
                    "gui.settings.providers.oauth_expired",
                    "The code expired before the sign-in finished. Start again.",
                    12.5,
                    450.0,
                    CLAY,
                ));
            } else {
                account = account.child(
                    shared_fill_plain(
                        "gui.settings.providers.oauth_code",
                        "Enter code {code} at",
                        &[("code", &oauth.code)],
                        12.5,
                        450.0,
                        MUTED,
                    )
                    .key("provider-oauth-code")
                    .wrap_anywhere(),
                );
                let uri = oauth.uri.clone();
                let link_uri = uri.clone();
                account = account.child(act_st_button_tx(
                    "provider-oauth-link",
                    &uri,
                    StButtonStyle::Ghost,
                    true,
                    true,
                    move |s: &mut State, tx: &mut rune::Tx| s.open_link(&link_uri, tx),
                ));
            }
        }
        conn = conn.child(provider_sec(
            "gui.settings.providers.account",
            "Account",
            None,
            account,
        ));
        conn = conn.child(provider_sec(
            "gui.settings.providers.billing",
            "Billing",
            None,
            row().w_full().pt(1.0).child(shared_plain(
                "gui.settings.providers.subscription",
                "Subscription",
                13.0,
                450.0,
                MUTED,
            )),
        ));
        return conn;
    }
    if base_place.is_some() {
        let input = provider_base_input(state, "http://localhost:11434")
            .on_submit(|s: &mut State, _| s.save_key());
        let row_el = row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(field_shell(input))
            .child(act_st_button(
                "provider-base-save",
                &btn_label,
                StButtonStyle::Normal,
                true,
                !state.provider_busy,
                State::save_key,
            ));
        conn = conn.child(provider_sec(
            "gui.settings.providers.base",
            "Service address",
            None,
            row_el,
        ));
    }
    if takes_key {
        let mut label_row = row().center_y().gap(8.0);
        let key_label_key = if needs_key {
            "gui.settings.providers.api_key"
        } else {
            "gui.settings.providers.api_key_optional"
        };
        let key_label_fallback = if needs_key {
            "API key"
        } else {
            "API key (optional)"
        };
        label_row = label_row.child(shared_plain(
            key_label_key,
            key_label_fallback,
            14.0,
            600.0,
            TEXT,
        ));
        if let Some(url) = provider
            .key_url
            .clone()
            .filter(|url| !url.trim().is_empty())
        {
            label_row = label_row.child(provider_key_link(url));
        }
        let placeholder = if provider.authenticated {
            shared_word("gui.settings.key_set_ph", "A new key here replaces it")
        } else {
            shared_word("gui.settings.providers.paste_key", "Paste an API key")
        };
        let field = text_input(&state.provider_key, TextStyle::new(13.0, 450.0).lh(19.0))
            .key("provider-key")
            .label(shared_word("gui.settings.providers.api_key", "API key"))
            .grow(1.0)
            .min_w(0.0)
            .h(34.0)
            .px(9.0)
            .color(color(TEXT))
            .placeholder(placeholder, color(MUTED))
            .disabled(state.provider_busy)
            .secure()
            .revealed(state.provider_visible)
            .on_edit(|s: &mut State| &mut s.provider_key)
            .on_submit(|s: &mut State, _| s.save_key());
        let eye_title = if state.provider_visible {
            shared_word("gui.key.hide", "Hide the key")
        } else {
            shared_word("gui.key.show", "Show the key")
        };
        let eye_icon = if state.provider_visible {
            &icons::EYE
        } else {
            &icons::EYE_OFF
        };
        let eye = row()
            .key(if state.provider_visible {
                "provider-key-hide"
            } else {
                "provider-key-show"
            })
            .role("button")
            .label(eye_title.clone())
            .help(eye_title)
            .focusable(true)
            .size(30.0, 34.0)
            .center()
            .radius(6.0)
            .hover_fill(color(WASH))
            .child(glyph(
                eye_icon,
                15.0,
                if state.provider_visible { GOLD } else { FAINT },
            ))
            .on_press(State::toggle_provider_key_visibility);
        let field_row = row()
            .w_full()
            .center_y()
            .radius(CTL_R)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .child(field)
            .child(eye);
        let mut key_row = row().w_full().center_y().gap(6.0).child(field_row);
        if needs_key {
            key_row = key_row.child(act_st_button(
                "provider-save",
                &btn_label,
                StButtonStyle::Normal,
                true,
                !state.provider_busy,
                State::save_key,
            ));
        } else {
            key_row = key_row.child(act_st_button(
                "provider-save",
                &shared_word("gui.settings.update", "Update"),
                StButtonStyle::Ghost,
                true,
                !state.provider_busy,
                State::save_key,
            ));
        }
        conn = conn.child(
            col()
                .w_full()
                .pt(4.0)
                .gap(8.0)
                .child(label_row)
                .child(key_row),
        );
    }
    if provider.authenticated {
        let tested = state.provider_probes.contains_key(&provider.slug)
            || state.provider_probe_busy.as_deref() == Some(provider.slug.as_str());
        let line = if tested {
            probe_note(state, &provider.slug).unwrap_or_else(|| el())
        } else {
            let title = shared_word("gui.settings.providers.probe_check", "Check connection");
            let slug = provider.slug.clone();
            row()
                .key("provider-probe-check")
                .role("button")
                .label(title.clone())
                .focusable(true)
                .px(2.0)
                .py(1.0)
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(plain(title, 12.5, 500.0, GOLD))
                .on_press(move |s: &mut State| s.recheck_provider(&slug))
        };
        conn = conn.child(row().w_full().pt(2.0).child(line));
    }
    if needs_key && (takes_base || provider.gateway || provider.auth_type == "endpoint") {
        let placeholder = if provider.needs_api_base {
            "https://".to_owned()
        } else {
            provider
                .default_api_base
                .clone()
                .filter(|base| !base.is_empty())
                .unwrap_or_else(|| shared_word("gui.settings.providers.base_default", "Default"))
        };
        conn = conn.child(provider_address_section(
            state,
            provider,
            "gui.settings.providers.api_base",
            "API address",
            None,
            &placeholder,
        ));
    }
    if provider.slug == "azure_openai" {
        let deploy = text_input(&state.provider_deploy, TextStyle::new(13.0, 450.0).lh(19.0))
            .key("provider-deployment")
            .label(shared_word(
                "gui.settings.providers.deployment",
                "Deployment",
            ))
            .w_full()
            .h(34.0)
            .px(9.0)
            .color(color(TEXT))
            .placeholder(
                shared_word(
                    "gui.settings.providers.deployment_ph",
                    "Leave empty when it equals the model ID",
                ),
                color(MUTED),
            )
            .disabled(state.provider_busy)
            .on_edit(|s: &mut State| &mut s.provider_deploy)
            .on_submit(|s: &mut State, _| s.commit_provider_deployment())
            .on_focus_lost(|s: &mut State, _| s.commit_provider_deployment());
        conn = conn.child(provider_sec(
            "gui.settings.providers.deployment",
            "Deployment",
            None,
            field_shell(deploy),
        ));
        let version = text_input(
            &state.provider_version,
            TextStyle::new(13.0, 450.0).lh(19.0),
        )
        .key("provider-api-version")
        .label(shared_word(
            "gui.settings.providers.api_version",
            "API version",
        ))
        .w_full()
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("2024-10-21".to_owned(), color(MUTED))
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_version)
        .on_submit(|s: &mut State, _| s.commit_provider_version())
        .on_focus_lost(|s: &mut State, _| s.commit_provider_version());
        conn = conn.child(provider_sec(
            "gui.settings.providers.api_version",
            "API version",
            None,
            field_shell(version),
        ));
    }
    let _ = endpoint_key;
    conn
}

pub(super) fn provider_models_section(state: &State, provider: &ProviderModels) -> El {
    let slug = provider.slug.clone();
    let open = state.provider_candidates_for.as_deref() == Some(slug.as_str());
    let add_title = shared_word("gui.settings.providers.add_model", "Add model");
    let add = row()
        .key("provider-add-model")
        .role("button")
        .label(add_title.clone())
        .expanded(open)
        .focusable(!state.provider_busy)
        .disabled(state.provider_busy)
        .h(27.0)
        .px(10.0)
        .center()
        .radius(7.0)
        .hover_fill(color(WASH))
        .child(plain(add_title, 12.5, 500.0, MUTED))
        .on_press(move |s: &mut State| s.open_provider_sheet(&slug));
    let head = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .child(shared_plain("gui.settings.providers.models", "Models", 14.0, 600.0, TEXT).grow(1.0))
        .child(add);
    let listed = &provider.configured_models;
    let all_open = state.provider_models_all.as_deref() == Some(provider.slug.as_str());
    let shown: Vec<&String> = if all_open || listed.len() <= 8 {
        listed.iter().collect()
    } else {
        listed.iter().take(8).collect()
    };
    let mut chips = row().w_full().flex_wrap().gap(6.0).pt(2.0);
    for model in shown {
        let model_id = model.clone();
        let own = model_own_id(provider, model);
        let remove_label = shared_fill(
            "gui.settings.providers.remove_model",
            "Remove {model}",
            &[("model", &model_id)],
        );
        chips = chips.child(
            row()
                .key(format!("provider-model-{model}"))
                .center_y()
                .gap(2.0)
                .px(8.0)
                .py(2.0)
                .radius(6.0)
                .fill(color(RAISED))
                .border_sides([1.0; 4], color(RULE))
                .help(model_id.clone())
                .child(plain(own, 12.0, 450.0, TEXT))
                .child(
                    row()
                        .key(format!("provider-model-remove-{model}"))
                        .role("button")
                        .label(remove_label.clone())
                        .help(remove_label)
                        .focusable(!state.provider_busy)
                        .disabled(state.provider_busy)
                        .size(18.0, 18.0)
                        .center()
                        .radius(4.0)
                        .hover_fill(color(WASH))
                        .child(plain("\u{d7}", 13.0, 500.0, FAINT))
                        .on_press(move |s: &mut State| s.remove_provider_model(&model_id)),
                ),
        );
    }
    if listed.len() > 8 {
        let more_label = if all_open {
            shared_word("gui.settings.providers.models_less", "Show fewer")
        } else {
            shared_fill(
                "gui.settings.providers.models_more",
                "{n} more",
                &[("n", &(listed.len() - 8).to_string())],
            )
        };
        let slug = provider.slug.clone();
        chips = chips.child(
            row()
                .key("provider-models-more")
                .role("button")
                .label(more_label.clone())
                .expanded(all_open)
                .focusable(true)
                .h(26.0)
                .px(6.0)
                .center()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(plain(more_label, 13.0, 450.0, MUTED))
                .on_press(move |s: &mut State| {
                    s.provider_models_all =
                        if s.provider_models_all.as_deref() == Some(slug.as_str()) {
                            None
                        } else {
                            Some(slug.clone())
                        };
                }),
        );
    }
    if listed.is_empty() {
        chips = chips.child(shared_plain(
            "gui.settings.providers.no_models_yet",
            "No models yet. Use \"Add model\" to pick from this vendor's list, or type an ID.",
            12.0,
            450.0,
            MUTED,
        ));
    }
    col().w_full().pt(14.0).gap(8.0).child(head).child(chips)
}

pub(super) fn kv_row(
    name: String,
    value: String,
    key: String,
    remove_key: String,
    remove_title: String,
    on_remove: impl Fn(&mut State) + 'static,
) -> El {
    row()
        .key(format!("{key}-{}", name))
        .w_full()
        .center_y()
        .gap(10.0)
        .px(10.0)
        .py(5.0)
        .fill(color(PAPER))
        .child(
            plain(name.clone(), 12.0, 500.0, TEXT)
                .font(TextStyle::new(12.0, 500.0).mono())
                .min_w(120.0)
                .truncate(),
        )
        .child(
            plain(value, 12.0, 450.0, FAINT)
                .font(TextStyle::new(12.0, 450.0).mono())
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        )
        .child(
            row()
                .key(remove_key)
                .role("button")
                .label(remove_title.clone())
                .help(remove_title)
                .focusable(true)
                .size(24.0, 24.0)
                .center()
                .radius(6.0)
                .hover_fill(color(RAISED))
                .child(plain("\u{2715}", 12.0, 500.0, FAINT))
                .on_press(on_remove),
        )
}

pub(super) fn provider_advanced(state: &State, provider: &ProviderModels) -> El {
    let slug = provider.slug.as_str();
    let open = state.provider_adv_open.as_deref() == Some(slug);
    let mut section = col().w_full().pt(14.0).gap(4.0);
    let label = shared_word("gui.settings.providers.advanced", "Advanced");
    let toggle_icon = if open {
        &icons::CHEVRON_DOWN
    } else {
        &icons::CHEVRON_RIGHT
    };
    section = section.child(
        row()
            .key("provider-advanced-toggle")
            .role("button")
            .label(label.clone())
            .expanded(open)
            .focusable(true)
            .gap(5.0)
            .center_y()
            .h(30.0)
            .px(4.0)
            .radius(6.0)
            .hover_fill(color(WASH))
            .child(glyph(toggle_icon, 12.0, MUTED))
            .child(plain(label, 12.5, 600.0, MUTED))
            .on_press(|s: &mut State| {
                let slug = s.provider.clone();
                if s.provider_adv_open.as_deref() == slug.as_deref() {
                    s.provider_adv_open = None;
                } else {
                    s.provider_adv_open = slug;
                    s.provider_ovl_menu_open = false;
                }
            }),
    );
    if !open {
        return section;
    }
    if provider_takes_key(provider)
        && !provider_takes_base(provider)
        && !provider.gateway
        && provider.auth_type != "endpoint"
    {
        let placeholder = provider
            .default_api_base
            .clone()
            .filter(|base| !base.is_empty())
            .unwrap_or_else(|| shared_word("gui.settings.providers.base_default", "Default"));
        section = section.child(provider_address_section(
            state,
            provider,
            "gui.settings.providers.base",
            "Service address",
            Some((
                "gui.settings.providers.base_override",
                "Overrides the default",
            )),
            &placeholder,
        ));
    }
    let headers: Vec<(String, String)> = provider
        .extra_headers
        .iter()
        .map(|(name, value)| (name.clone(), value.clone()))
        .collect();
    let mut header_body = col().w_full().gap(8.0);
    if !headers.is_empty() {
        let mut list = col()
            .w_full()
            .gap(1.0)
            .radius(8.0)
            .fill(color(RULE))
            .border_sides([1.0; 4], color(RULE))
            .clip_rounded(8.0);
        for (name, value) in &headers {
            let name = name.clone();
            let value = value.clone();
            let remove_name = name.clone();
            let title = shared_fill(
                "gui.settings.providers.remove_header",
                "Remove {name}",
                &[("name", &name)],
            );
            list = list.child(kv_row(
                name.clone(),
                value,
                "provider-header".into(),
                format!("provider-header-remove-{name}"),
                title,
                move |s: &mut State| s.remove_provider_header(&remove_name),
            ));
        }
        header_body = header_body.child(list);
    }
    if state.provider_hdr_add {
        let name_input = text_input(
            &state.provider_header_name,
            TextStyle::new(13.0, 450.0).lh(19.0),
        )
        .key("provider-header-name")
        .label(shared_word(
            "gui.settings.providers.header_name_ph",
            "Name, e.g. APP-Code",
        ))
        .grow(1.0)
        .min_w(110.0)
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            shared_word(
                "gui.settings.providers.header_name_ph",
                "Name, e.g. APP-Code",
            ),
            color(MUTED),
        )
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_header_name)
        .on_submit(|s: &mut State, _| s.commit_provider_header_form());
        let value_input = text_input(
            &state.provider_header_value,
            TextStyle::new(13.0, 450.0).lh(19.0),
        )
        .key("provider-header-value")
        .label(shared_word(
            "gui.settings.providers.header_value_ph",
            "Value",
        ))
        .grow(1.0)
        .min_w(110.0)
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            shared_word("gui.settings.providers.header_value_ph", "Value"),
            color(MUTED),
        )
        .disabled(state.provider_busy)
        .secure()
        .on_edit(|s: &mut State| &mut s.provider_header_value)
        .on_submit(|s: &mut State, _| s.commit_provider_header_form());
        header_body = header_body.child(
            row()
                .key("provider-header-form")
                .w_full()
                .center_y()
                .gap(7.0)
                .child(field_shell(name_input).grow(1.0))
                .child(field_shell(value_input).grow(1.0))
                .child(act_st_button(
                    "provider-header-save",
                    &shared_word("gui.add", "Add"),
                    StButtonStyle::Normal,
                    true,
                    !state.provider_busy,
                    State::commit_provider_header_form,
                ))
                .child(act_st_button(
                    "provider-header-cancel",
                    &shared_word("gui.cancel", "Cancel"),
                    StButtonStyle::Ghost,
                    true,
                    true,
                    |s: &mut State| {
                        s.provider_hdr_add = false;
                        s.provider_header_name = TextEdit::new("");
                        s.provider_header_value = TextEdit::new("").secure();
                    },
                )),
        );
    } else {
        let add_key = if headers.is_empty() {
            "gui.add"
        } else {
            "gui.settings.providers.add_another"
        };
        let add_fallback = if headers.is_empty() {
            "Add"
        } else {
            "+ Add another"
        };
        header_body = header_body.child(row().w_full().child(act_st_button(
            "provider-header-add",
            &shared_word(add_key, add_fallback),
            StButtonStyle::Ghost,
            true,
            !state.provider_busy,
            |s: &mut State| {
                s.provider_hdr_add = true;
                s.provider_ovl_add = false;
                s.provider_ovl_menu_open = false;
                s.provider_error = None;
            },
        )));
    }
    section = section.child(provider_sec(
        "gui.settings.providers.headers",
        "Custom request headers",
        None,
        header_body,
    ));
    let overlays = state.provider_overlays(slug);
    let mut overlay_body = col().w_full().gap(8.0);
    if !overlays.is_empty() {
        let mut list = col()
            .w_full()
            .gap(1.0)
            .radius(8.0)
            .fill(color(RULE))
            .border_sides([1.0; 4], color(RULE))
            .clip_rounded(8.0);
        for overlay in &overlays {
            let mut summary = if overlay.label.is_empty() {
                overlay.model.clone()
            } else {
                overlay.label.clone()
            };
            if !overlay.description.is_empty() {
                summary.push_str(" \u{b7} ");
                summary.push_str(&overlay.description);
            }
            if !overlay.reasoning_efforts.is_empty() {
                summary.push_str(" \u{b7} ");
                summary.push_str(&overlay.reasoning_efforts.join(", "));
            }
            let model_id = overlay.model.clone();
            let title = shared_fill(
                "gui.settings.providers.remove_label",
                "Remove the name for {model}",
                &[("model", &overlay.model)],
            );
            list = list.child(kv_row(
                overlay.model.clone(),
                summary,
                "provider-overlay".into(),
                format!("provider-overlay-clear-{}", model_id),
                title,
                move |s: &mut State| s.clear_provider_overlay(&model_id),
            ));
        }
        overlay_body = overlay_body.child(list);
    }
    if state.provider_ovl_add {
        let model_field = if !provider.configured_models.is_empty() {
            let selected = if state.provider_overlay_model.text.is_empty() {
                provider
                    .configured_models
                    .first()
                    .cloned()
                    .unwrap_or_default()
            } else {
                state.provider_overlay_model.text.clone()
            };
            let title = shared_word("gui.settings.providers.model_id", "Model ID");
            row()
                .key("provider-overlay-model-select")
                .role("button")
                .label(title.clone())
                .has_popup(HasPopup::Listbox)
                .expanded(state.provider_ovl_menu_open)
                .focusable(!state.provider_busy)
                .disabled(state.provider_busy)
                .grow(1.0)
                .min_w(0.0)
                .h(34.0)
                .px(9.0)
                .center_y()
                .radius(CTL_R)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .child(
                    plain(selected, 13.0, 450.0, TEXT)
                        .font(TextStyle::new(13.0, 450.0).mono())
                        .truncate(),
                )
                .on_press(|s: &mut State| {
                    s.provider_ovl_menu_open = !s.provider_ovl_menu_open;
                })
        } else {
            let input = text_input(
                &state.provider_overlay_model,
                TextStyle::new(13.0, 450.0).lh(19.0),
            )
            .key("provider-overlay-model")
            .label(shared_word("gui.settings.providers.model_id", "Model ID"))
            .grow(1.0)
            .min_w(110.0)
            .h(34.0)
            .px(9.0)
            .color(color(TEXT))
            .placeholder(
                shared_word("gui.settings.providers.model_id", "Model ID"),
                color(MUTED),
            )
            .disabled(state.provider_busy)
            .on_edit(|s: &mut State| &mut s.provider_overlay_model);
            field_shell(input).grow(1.0)
        };
        let label_input = text_input(
            &state.provider_overlay_label,
            TextStyle::new(13.0, 450.0).lh(19.0),
        )
        .key("provider-overlay-label")
        .label(shared_word("gui.settings.providers.label_ph", "Shown as"))
        .grow(1.0)
        .min_w(110.0)
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            shared_word("gui.settings.providers.label_ph", "Shown as"),
            color(MUTED),
        )
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_overlay_label);
        let description_input = text_input(
            &state.provider_overlay_description,
            TextStyle::new(13.0, 450.0).lh(19.0),
        )
        .key("provider-overlay-description")
        .label(shared_word(
            "gui.settings.providers.description_ph",
            "Description (optional)",
        ))
        .grow(1.0)
        .min_w(110.0)
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            shared_word(
                "gui.settings.providers.description_ph",
                "Description (optional)",
            ),
            color(MUTED),
        )
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_overlay_description);
        let effort_input = text_input(
            &state.provider_overlay_efforts,
            TextStyle::new(13.0, 450.0).lh(19.0),
        )
        .key("provider-overlay-efforts")
        .label(shared_word(
            "gui.settings.providers.effort_ph",
            "Effort levels (comma-separated)",
        ))
        .grow(1.0)
        .min_w(110.0)
        .h(34.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(
            shared_word(
                "gui.settings.providers.effort_ph",
                "Effort levels (comma-separated)",
            ),
            color(MUTED),
        )
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_overlay_efforts);
        overlay_body = overlay_body.child(
            row()
                .key("provider-overlay-form")
                .w_full()
                .center_y()
                .gap(7.0)
                .child(model_field)
                .child(field_shell(label_input).grow(1.0))
                .child(field_shell(description_input).grow(1.0))
                .child(field_shell(effort_input).grow(1.0))
                .child(act_st_button(
                    "provider-overlay-save",
                    &shared_word("gui.add", "Add"),
                    StButtonStyle::Normal,
                    true,
                    !state.provider_busy,
                    State::commit_provider_overlay_form,
                ))
                .child(act_st_button(
                    "provider-overlay-cancel",
                    &shared_word("gui.cancel", "Cancel"),
                    StButtonStyle::Ghost,
                    true,
                    true,
                    |s: &mut State| {
                        s.provider_ovl_add = false;
                        s.provider_ovl_menu_open = false;
                        s.provider_overlay_model = TextEdit::new("");
                        s.provider_overlay_label = TextEdit::new("");
                        s.provider_overlay_description = TextEdit::new("");
                        s.provider_overlay_efforts = TextEdit::new("");
                    },
                )),
        );
    } else {
        let add_key = if overlays.is_empty() {
            "gui.add"
        } else {
            "gui.settings.providers.add_another"
        };
        let add_fallback = if overlays.is_empty() {
            "Add"
        } else {
            "+ Add another"
        };
        let first_model = provider.configured_models.first().cloned();
        overlay_body = overlay_body.child(row().w_full().child(act_st_button(
            "provider-overlay-add",
            &shared_word(add_key, add_fallback),
            StButtonStyle::Ghost,
            true,
            !state.provider_busy,
            move |s: &mut State| {
                s.provider_ovl_add = true;
                s.provider_hdr_add = false;
                s.provider_ovl_menu_open = false;
                s.provider_error = None;
                s.provider_overlay_model = TextEdit::new(first_model.as_deref().unwrap_or(""));
                s.provider_overlay_label = TextEdit::new("");
                s.provider_overlay_description = TextEdit::new("");
                s.provider_overlay_efforts = TextEdit::new("");
            },
        )));
    }
    section = section.child(provider_sec(
        "gui.settings.providers.display_names",
        "Model display names",
        None,
        overlay_body,
    ));
    section
}

pub(super) fn provider_detail(state: &State, provider: &ProviderModels) -> El {
    let slug = provider.slug.clone();
    let kind = provider_kind(provider);
    let mut main = col()
        .key(format!("provider-detail-{}", provider.slug))
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .h_full()
        .gap(8.0)
        .scroll(ScrollSpec::default())
        .child(provider_head(state, provider))
        .child(provider_connection(state, provider))
        .child(provider_models_section(state, provider));
    if kind != "oauth" {
        main = main.child(provider_advanced(state, provider));
    }
    if provider.authenticated {
        let disconnect_key = match kind {
            "oauth" => (
                "gui.settings.providers.disconnect_auth",
                "Disconnect authorisation",
            ),
            "local" => (
                "gui.settings.providers.disconnect_local",
                "Disconnect this server",
            ),
            _ => (
                "gui.settings.providers.disconnect_key",
                "Disconnect and clear the key",
            ),
        };
        main = main.child(
            row()
                .key("provider-foot")
                .w_full()
                .pt(16.0)
                .mt(16.0)
                .border_sides([1.0, 0.0, 0.0, 0.0], color(RULE))
                .child(act_st_button(
                    "provider-disconnect",
                    &shared_word(disconnect_key.0, disconnect_key.1),
                    StButtonStyle::Danger,
                    true,
                    !state.provider_busy,
                    State::disconnect_provider,
                )),
        );
    }
    if let Some(error) = state
        .provider_error
        .as_deref()
        .filter(|text| !text.is_empty())
    {
        main = main.child(
            row()
                .key("provider-error")
                .role("alert")
                .w_full()
                .pt(6.0)
                .child(plain(error.to_owned(), 13.0, 500.0, CLAY).wrap_anywhere()),
        );
    }
    let _ = slug;
    main
}

pub(super) fn providers_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-providers-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .padding(16.0)
        .gap(12.0)
        .fill(color(PANEL));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    let Some(options) = &state.models else {
        let message = if state.model_busy {
            "Loading providers..."
        } else {
            "No provider catalogue available."
        };
        return panel
            .child(shared_plain(
                "gui.settings.providers.title",
                "Providers \u{b7} {n}",
                15.0,
                600.0,
                MUTED,
            ))
            .child(label(message, 14.0, 500.0, MUTED));
    };
    let current = current_chat_provider(state);
    let rows = provider_rows(&options.providers, &state.prov_q.text, state.prov_filt);
    let search_placeholder = shared_word("gui.model.prov_search_ph", "Search providers...");
    let search = text_input(&state.prov_q, TextStyle::new(14.0, 450.0).lh(20.0))
        .key("provider-search")
        .label(search_placeholder.clone())
        .grow(1.0)
        .min_w(0.0)
        .h(34.0)
        .px(11.0)
        .radius(CTL_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .placeholder(search_placeholder, color(MUTED))
        .on_edit(|s: &mut State| &mut s.prov_q);
    let filter_title = shared_word("gui.model.prov_filter_tip", "Filter providers");
    let filter_toggle = row()
        .key("provider-filter-toggle")
        .role("button")
        .label(filter_title.clone())
        .help(filter_title)
        .has_popup(HasPopup::Menu)
        .expanded(state.prov_filt_open)
        .focusable(true)
        .size(34.0, 34.0)
        .center()
        .radius(CTL_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH))
        .child(glyph(&icons::FILTER, 15.0, MUTED))
        .on_press(|s: &mut State| s.prov_filt_open = !s.prov_filt_open);
    let side = col()
        .key("provider-side")
        .w(300.0)
        .h_full()
        .min_h(0.0)
        .gap(9.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(search)
                .child(filter_toggle),
        );
    let list_body = if rows.is_empty() {
        col()
            .key("provider-list-empty")
            .w_full()
            .pt(28.0)
            .center()
            .gap(8.0)
            .child(glyph(&icons::SEARCH, 20.0, FAINT))
            .child(shared_plain(
                "gui.model.prov_no_match",
                "No provider matches that.",
                13.0,
                450.0,
                MUTED,
            ))
    } else {
        let selected_slug = state
            .provider
            .clone()
            .filter(|slug| options.providers.iter().any(|p| &p.slug == slug))
            .or_else(|| {
                (!current.is_empty() && options.providers.iter().any(|p| p.slug == current))
                    .then(|| current.clone())
            });
        let list = col()
            .key("provider-list")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .scroll(ScrollSpec::default())
            .gap(1.0)
            .children(rows.into_iter().map(|provider| {
                provider_row(
                    state,
                    provider,
                    selected_slug.as_deref() == Some(provider.slug.as_str()),
                    &current,
                )
            }));
        list.scroll_bar_styled(overlay_bar())
    };
    let side = side.child(list_body);
    let shown = {
        let wanted = state
            .provider
            .clone()
            .or_else(|| (!current.is_empty()).then(|| current.clone()));
        wanted.and_then(|slug| {
            options
                .providers
                .iter()
                .find(|provider| provider.slug == slug)
        })
    };
    let detail = match shown {
        Some(provider) => provider_detail(state, provider),
        None => col()
            .key("provider-none")
            .grow(1.0)
            .min_w(0.0)
            .h_full()
            .center()
            .gap(10.0)
            .child(glyph(&icons::LIST_VIEW, 22.0, FAINT))
            .child(shared_plain(
                "gui.settings.providers.pick_one",
                "Choose a provider on the left",
                14.0,
                450.0,
                MUTED,
            )),
    };
    panel.child(
        row()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(12.0)
            .child(side)
            .child(el().w(1.0).h_full().fill(color(RULE)))
            .child(detail),
    )
}

pub(super) fn provider_sheet(state: &State, provider: &ProviderModels) -> El {
    let candidates = &state.provider_candidates;
    let query = state.provider_candidates_q.text.trim().to_owned();
    let needle = query.to_lowercase();
    let kind = state.provider_candidates_kind.as_str();
    let all_rows = sheet_all_rows(provider, candidates);
    let exact = !needle.is_empty()
        && all_rows.iter().any(|candidate| {
            model_bare_id(provider, &candidate.id) == model_bare_id(provider, &query)
        });
    let shown_rows = sheet_shown_rows(provider, candidates, &query, kind);
    let counts = sheet_kind_counts(provider, candidates, &query);
    let picked = sheet_picked_effective(provider, candidates, &state.provider_picked);
    let addable = sheet_unadded_rows(provider, candidates);
    let title = shared_word("gui.settings.providers.add_model", "Add model");
    let search_ph = shared_word("gui.model.add_ph", "A model ID the catalogue lacks");
    let mut sheet = col()
        .key("provider-sheet")
        .role("dialog")
        .label(title)
        .w(430.0)
        .gap(0.0)
        .radius(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&elevation(light_mode()))
        .transition(appear());
    let search = text_input(
        &state.provider_candidates_q,
        TextStyle::new(14.0, 450.0).lh(20.0),
    )
    .key("provider-sheet-search")
    .label(search_ph.clone())
    .grow(1.0)
    .min_w(0.0)
    .h(34.0)
    .px(8.0)
    .color(color(TEXT))
    .placeholder(search_ph, color(MUTED))
    .on_edit(|s: &mut State| {
        s.provider_candidates_typed = None;
        &mut s.provider_candidates_q
    });
    let provider_for_submit = provider.clone();
    let search = search.on_submit(move |s: &mut State, _| {
        let q = s.provider_candidates_q.text.trim().to_owned();
        let rows = sheet_shown_rows(
            &provider_for_submit,
            &s.provider_candidates,
            &q,
            &s.provider_candidates_kind,
        );
        let all = sheet_all_rows(&provider_for_submit, &s.provider_candidates);
        let exact = !q.is_empty()
            && all.iter().any(|candidate| {
                model_bare_id(&provider_for_submit, &candidate.id)
                    == model_bare_id(&provider_for_submit, &q)
            });
        if !q.is_empty() && !exact && rows.is_empty() {
            s.add_typed_provider_model();
        } else {
            s.add_sheet_picked_models();
        }
    });
    sheet = sheet.child(
        row()
            .key("provider-sheet-search-row")
            .w_full()
            .center_y()
            .gap(8.0)
            .px(12.0)
            .py(8.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], color(RULE))
            .child(glyph(&icons::SEARCH, 14.0, FAINT))
            .child(search),
    );
    if counts.len() > 2 {
        let mut tabs = row().w_full().gap(5.0).px(10.0).py(6.0).flex_wrap();
        for (kind_id, count) in &counts {
            let selected = kind == kind_id;
            let label_text = if kind_id == "all" {
                format!("{} {}", shared_word("gui.model.kind_all", "All"), count)
            } else {
                format!(
                    "{} {}",
                    shared_word(model_type_key(kind_id), model_type_fallback(kind_id)),
                    count
                )
            };
            let kind_owned = kind_id.clone();
            tabs = tabs.child(
                row()
                    .key(format!("provider-sheet-kind-{kind_id}"))
                    .role("button")
                    .label(label_text.clone())
                    .checked(selected)
                    .focusable(true)
                    .h(26.0)
                    .px(8.0)
                    .center_y()
                    .gap(5.0)
                    .radius(7.0)
                    .fill(if selected {
                        color(PAPER)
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
                    )
                    .hover_fill(color(WASH))
                    .child(plain(
                        label_text,
                        13.0,
                        500.0,
                        if selected { TEXT } else { MUTED },
                    ))
                    .on_press(move |s: &mut State| s.set_provider_sheet_kind(&kind_owned)),
            );
        }
        sheet = sheet.child(
            col()
                .w_full()
                .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE_SOFT))
                .child(tabs),
        );
    }
    let mut body = col()
        .key("provider-sheet-body")
        .w_full()
        .max_h(300.0)
        .scroll(ScrollSpec::default())
        .padding(6.0)
        .gap(2.0);
    if state.provider_candidates_loading {
        body = body.child(
            row()
                .key("provider-sheet-waiting")
                .w_full()
                .center_y()
                .gap(8.0)
                .px(12.0)
                .py(14.0)
                .child(spinner(13.0, MUTED))
                .child(shared_fill_plain(
                    "gui.settings.providers.fetching",
                    "Fetching the model list from {name}",
                    &[("name", &provider.name)],
                    13.0,
                    450.0,
                    FAINT,
                )),
        );
    }
    if state.provider_candidates_failed {
        body = body.child(
            row()
                .key("provider-sheet-note")
                .w_full()
                .px(12.0)
                .py(8.0)
                .child(shared_plain(
                    "gui.settings.providers.no_list",
                    "This vendor has no model list endpoint; type a model ID",
                    12.5,
                    450.0,
                    FAINT,
                )),
        );
    }
    if !state.provider_candidates_loading {
        for (group_name, group_rows) in sheet_groups(&shown_rows, provider) {
            let filled: Vec<String> = group_rows
                .iter()
                .map(|candidate| candidate.id.clone())
                .filter(|id| picked.contains(id))
                .collect();
            if !group_name.is_empty() {
                let all_on = filled.len() == group_rows.len() && !group_rows.is_empty();
                let mixed = !filled.is_empty() && !all_on;
                let ids: Vec<String> = group_rows
                    .iter()
                    .map(|candidate| candidate.id.clone())
                    .collect();
                let tick = if all_on {
                    "\u{2713}"
                } else if mixed {
                    "\u{2013}"
                } else {
                    ""
                };
                let group_label = shared_fill(
                    "gui.settings.providers.pick_group",
                    "Select all of {name}",
                    &[("name", &group_name)],
                );
                body = body.child(
                    row()
                        .key(format!("provider-sheet-group-{group_name}"))
                        .role("checkbox")
                        .label(group_label.clone())
                        .help(group_label)
                        .checked(all_on)
                        .focusable(true)
                        .w_full()
                        .center_y()
                        .gap(9.0)
                        .mt(6.0)
                        .px(8.0)
                        .py(5.0)
                        .radius(7.0)
                        .hover_fill(color(WASH))
                        .child(
                            el().size(14.0, 14.0)
                                .center()
                                .radius(4.0)
                                .border_sides([1.0; 4], color(RULE))
                                .child(plain(tick, 11.0, 600.0, GOLD)),
                        )
                        .child(plain(group_name.clone(), 11.0, 600.0, MUTED).grow(1.0))
                        .child(plain(group_rows.len().to_string(), 10.0, 450.0, FAINT))
                        .on_press(move |s: &mut State| {
                            s.set_provider_picked(&ids, !all_on);
                        }),
                );
            }
            for candidate in group_rows {
                let has = picked.contains(&candidate.id);
                let name = sheet_row_name(&candidate, &group_name, provider);
                let model_id = candidate.id.clone();
                let kind_word = if candidate.kind.is_empty() || candidate.kind == "text" {
                    String::new()
                } else {
                    shared_word(
                        model_type_key(&candidate.kind),
                        model_type_fallback(&candidate.kind),
                    )
                };
                let mut row_el = row()
                    .key(format!("provider-sheet-row-{}", candidate.id))
                    .role("menuitemcheckbox")
                    .label(candidate.id.clone())
                    .help(candidate.id.clone())
                    .checked(has)
                    .focusable(true)
                    .w_full()
                    .center_y()
                    .gap(9.0)
                    .px(if group_name.is_empty() { 8.0 } else { 30.0 })
                    .py(6.0)
                    .radius(7.0)
                    .hover_fill(color(WASH))
                    .child(
                        el().size(14.0, 14.0)
                            .center()
                            .radius(4.0)
                            .border_sides([1.0; 4], color(RULE))
                            .child(plain(if has { "\u{2713}" } else { "" }, 11.0, 600.0, GOLD)),
                    )
                    .child(
                        plain(name, 13.0, 450.0, TEXT)
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    );
                if !kind_word.is_empty() {
                    row_el = row_el.child(plain(kind_word, 10.5, 450.0, FAINT));
                }
                body = body.child(row_el.on_press(move |s: &mut State| {
                    s.toggle_provider_candidate(&model_id);
                }));
            }
        }
        if !query.is_empty() && !exact {
            let model = query.clone();
            let typed_kind = state.provider_candidates_typed.clone().or_else(|| {
                let guessed = guess_model_kind(&model);
                (guessed != "text").then(|| guessed.to_owned())
            });
            let kind_label = typed_kind
                .as_deref()
                .map(|kind| shared_word(model_type_key(kind), model_type_fallback(kind)))
                .unwrap_or_else(|| shared_word("gui.model.type.auto", "Auto"));
            let type_label = shared_word("gui.model.add_type", "Model type");
            let add_id_label = shared_word("gui.model.add_id", "Model ID");
            body = body.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .child(
                        row()
                            .key("provider-sheet-add-typed")
                            .role("button")
                            .label(format!("{add_id_label} {model}"))
                            .focusable(true)
                            .grow(1.0)
                            .min_w(0.0)
                            .center_y()
                            .gap(8.0)
                            .px(8.0)
                            .py(6.0)
                            .radius(7.0)
                            .hover_fill(color(WASH))
                            .child(plain("+", 12.0, 600.0, GOLD))
                            .child(
                                plain(model, 12.5, 500.0, GOLD)
                                    .grow(1.0)
                                    .min_w(0.0)
                                    .truncate(),
                            )
                            .child(plain(add_id_label.clone(), 10.5, 450.0, FAINT))
                            .on_press(|s: &mut State| s.add_typed_provider_model()),
                    )
                    .child(
                        row()
                            .key("provider-sheet-typed-kind")
                            .role("button")
                            .label(type_label)
                            .focusable(true)
                            .px(6.0)
                            .py(1.0)
                            .radius(5.0)
                            .border_sides([1.0; 4], color(RULE))
                            .hover_fill(color(RAISED))
                            .child(plain(kind_label, 11.0, 500.0, MUTED))
                            .on_press(|s: &mut State| s.cycle_provider_sheet_typed_kind()),
                    ),
            );
        }
        if shown_rows.is_empty() && query.is_empty() {
            let empty_key = if provider.configured_models.is_empty() {
                "gui.settings.providers.no_models_yet"
            } else {
                "gui.settings.providers.all_added"
            };
            let fallback = if provider.configured_models.is_empty() {
                "No models yet. Use \"Add model\" to pick from this vendor's list, or type an ID."
            } else {
                "Every model this vendor lists is already added. Type an ID to add one it does not list."
            };
            body = body.child(
                col()
                    .key("provider-sheet-empty")
                    .w_full()
                    .px(12.0)
                    .py(18.0)
                    .center()
                    .child(shared_plain(empty_key, fallback, 13.0, 450.0, FAINT).center()),
            );
        }
    }
    sheet = sheet.child(body.scroll_bar_styled(overlay_bar()));
    let mut foot = row()
        .key("provider-sheet-foot")
        .w_full()
        .center_y()
        .gap(8.0)
        .px(12.0)
        .py(8.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(SET_RULE_SOFT));
    if !shown_rows.is_empty() {
        let ids: Vec<String> = shown_rows
            .iter()
            .map(|candidate| candidate.id.clone())
            .collect();
        let shown_on = ids.iter().filter(|id| picked.contains(id)).count();
        let all_on = shown_on == shown_rows.len();
        let mixed = shown_on > 0 && !all_on;
        let tick = if all_on {
            "\u{2713}"
        } else if mixed {
            "\u{2013}"
        } else {
            ""
        };
        let all_label = shared_word("gui.settings.providers.pick_all", "Select all");
        foot = foot.child(
            row()
                .key("provider-sheet-all")
                .role("checkbox")
                .label(all_label.clone())
                .checked(all_on)
                .focusable(true)
                .center_y()
                .gap(7.0)
                .px(4.0)
                .py(2.0)
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(
                    el().size(14.0, 14.0)
                        .center()
                        .radius(4.0)
                        .border_sides([1.0; 4], color(RULE))
                        .child(plain(tick, 11.0, 600.0, GOLD)),
                )
                .child(plain(all_label, 12.0, 450.0, TEXT))
                .child(plain(shown_rows.len().to_string(), 11.0, 450.0, FAINT))
                .on_press(move |s: &mut State| {
                    s.set_provider_picked(&ids, !all_on);
                }),
        );
        foot = foot.child(el().grow(1.0));
    }
    if !addable.is_empty() {
        let add_label = shared_fill(
            "gui.settings.providers.add_picked",
            "Add ({n})",
            &[("n", &picked.len().to_string())],
        );
        foot = foot.child(act_st_button(
            "provider-sheet-add",
            &add_label,
            StButtonStyle::Primary,
            true,
            !picked.is_empty() && !state.provider_busy,
            State::add_sheet_picked_models,
        ));
    }
    sheet = sheet.child(foot);
    sheet.anchored(
        "provider-add-model",
        rune::Side::Bottom,
        rune::Align::End,
        6.0,
    )
}

pub(super) fn provider_overlay_model_menu(state: &State, provider: &ProviderModels) -> El {
    let mut panel = col()
        .key("provider-overlay-model-menu")
        .role("listbox")
        .w(300.0)
        .max_h(240.0)
        .scroll(ScrollSpec::default())
        .padding(4.0)
        .gap(1.0)
        .radius(10.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&elevation(light_mode()));
    let selected = if state.provider_overlay_model.text.is_empty() {
        provider
            .configured_models
            .first()
            .cloned()
            .unwrap_or_default()
    } else {
        state.provider_overlay_model.text.clone()
    };
    for model in &provider.configured_models {
        let is_on = *model == selected;
        let model_id = model.clone();
        panel = panel.child(
            row()
                .key(format!("provider-overlay-model-option-{model}"))
                .role("option")
                .label(model.clone())
                .checked(is_on)
                .focusable(true)
                .w_full()
                .h(30.0)
                .px(8.0)
                .center_y()
                .radius(6.0)
                .fill(if is_on {
                    color(WASH)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(WASH))
                .child(
                    plain(model.clone(), 12.5, 450.0, TEXT)
                        .font(TextStyle::new(12.5, 450.0).mono())
                        .truncate(),
                )
                .on_press(move |s: &mut State| {
                    s.provider_overlay_model = TextEdit::new(&model_id);
                    s.provider_ovl_menu_open = false;
                }),
        );
    }
    panel.anchored(
        "provider-overlay-model-select",
        rune::Side::Bottom,
        rune::Align::Start,
        4.0,
    )
}

#[cfg(test)]
mod provider_view_tests {
    use super::{probe_text, probe_tone};
    use crate::protocol::ConnectProbe;

    fn probed(status: &str, models_count: Option<u64>) -> ConnectProbe {
        ConnectProbe {
            ok: status == "valid",
            status: status.into(),
            models_count,
            ..Default::default()
        }
    }

    #[test]
    fn probe_words_cover_every_status() {
        assert_eq!(
            probe_text(&probed("valid", Some(2))),
            crate::i18n::shared_fill("gui.settings.providers.probe_valid", &[("n", "2")])
        );
        assert_eq!(
            probe_text(&probed("valid", None)),
            crate::i18n::shared("gui.settings.providers.probe_valid_plain").unwrap_or_default()
        );
        for (status, key) in [
            ("invalid_key", "gui.settings.providers.probe_invalid_saved"),
            ("no_credits", "gui.settings.providers.probe_no_credits"),
            ("rate_limited", "gui.settings.providers.probe_rate_limited"),
            ("network_error", "gui.settings.providers.probe_unreachable"),
            ("proxy_unreachable", "gui.settings.providers.probe_proxy"),
            (
                "certificate_untrusted",
                "gui.settings.providers.probe_certificate",
            ),
            (
                "no_probe_endpoint",
                "gui.settings.providers.probe_no_endpoint",
            ),
            ("key_unchecked", "gui.settings.providers.probe_unchecked"),
        ] {
            assert_eq!(
                probe_text(&probed(status, None)),
                crate::i18n::shared(key).unwrap_or_default(),
                "{status}"
            );
        }
        assert_eq!(
            probe_text(&probed("http_429", None)),
            crate::i18n::shared_fill(
                "gui.settings.providers.probe_unknown",
                &[("status", "http_429")]
            )
        );
    }

    #[test]
    fn probe_tones_match_the_react_tiers() {
        assert_eq!(probe_tone(&probed("valid", None)), "ok");
        assert_eq!(probe_tone(&probed("key_unchecked", None)), "muted");
        assert_eq!(probe_tone(&probed("no_probe_endpoint", None)), "muted");
        assert_eq!(probe_tone(&probed("invalid_key", None)), "warn");
        assert_eq!(probe_tone(&probed("http_500", None)), "warn");
    }
}
