//! The settings dialog's model providers and roles pages, their pickers,
//! and the overlays they raise.

use super::*;

pub(super) const PICKER_FOLD: usize = 6;

fn glass_panel(panel: El) -> El {
    let ink = color(INK);
    let edge = color(LINE).alpha(0.55);
    panel
        .fill(Color::TRANSPARENT)
        .gradient(ink.alpha(0.86), ink.alpha(0.76))
        .backdrop_blur(rune::BackdropBlur::new(20.0).saturate(1.4))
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
}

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

const MODEL_TAG_ORDER: [(&str, &'static Icon, &str, &str); 13] = [
    (
        "reasoning",
        &icons::TAG_REASONING,
        "gui.model.cap.reasoning",
        "Reasoning",
    ),
    (
        "function-call",
        &icons::TAG_FUNCTION_CALL,
        "gui.model.cap.function_call",
        "Tool calls",
    ),
    (
        "structured-output",
        &icons::TAG_STRUCTURED_OUTPUT,
        "gui.model.cap.structured_output",
        "Structured output",
    ),
    (
        "image-recognition",
        &icons::TAG_IMAGE_RECOGNITION,
        "gui.model.cap.image_in",
        "Reads images",
    ),
    (
        "audio-recognition",
        &icons::TAG_AUDIO_RECOGNITION,
        "gui.model.cap.audio_in",
        "Reads audio",
    ),
    (
        "video-recognition",
        &icons::TAG_VIDEO_RECOGNITION,
        "gui.model.cap.video_in",
        "Reads video",
    ),
    (
        "file-input",
        &icons::TAG_FILE_INPUT,
        "gui.model.cap.file_in",
        "Takes files",
    ),
    (
        "image-generation",
        &icons::TAG_IMAGE_GENERATION,
        "gui.model.cap.image_out",
        "Makes images",
    ),
    (
        "audio-generation",
        &icons::TAG_AUDIO_GENERATION,
        "gui.model.cap.audio_out",
        "Makes audio",
    ),
    (
        "video-generation",
        &icons::TAG_VIDEO_GENERATION,
        "gui.model.cap.video_out",
        "Makes video",
    ),
    (
        "embedding",
        &icons::TAG_EMBEDDING,
        "gui.model.cap.embedding",
        "Embeddings",
    ),
    (
        "rerank",
        &icons::TAG_RERANK,
        "gui.model.cap.rerank",
        "Reranking",
    ),
    (
        "computer-use",
        &icons::TAG_COMPUTER_USE,
        "gui.model.cap.computer_use",
        "Computer use",
    ),
];

pub(super) fn kind_glyph(kind: &str) -> Option<&'static Icon> {
    match kind {
        "text" => Some(&icons::TAG_TEXT),
        "image" => Some(&icons::TAG_IMAGE_GENERATION),
        "audio" => Some(&icons::TAG_AUDIO_GENERATION),
        "video" => Some(&icons::TAG_VIDEO_GENERATION),
        "embedding" => Some(&icons::TAG_EMBEDDING),
        "reranker" => Some(&icons::TAG_RERANK),
        _ => None,
    }
}

pub(super) fn context_label(tokens: u64) -> String {
    if tokens >= 1_000_000 {
        let millions = tokens as f64 / 1_000_000.0;
        if millions >= 10.0 || millions.fract() == 0.0 {
            format!("{}M", millions.round() as u64)
        } else {
            format!("{millions:.1}M")
        }
    } else if tokens >= 1000 {
        format!("{}K", (tokens as f64 / 1000.0).round() as u64)
    } else {
        tokens.to_string()
    }
}

fn modality_sentence(input: &[String], output: &[String]) -> String {
    let name = |value: &str| {
        crate::i18n::shared(&format!("gui.model.modality.{value}"))
            .unwrap_or_else(|| value.to_owned())
    };
    let mut parts = Vec::new();
    if !input.is_empty() {
        let list = input
            .iter()
            .map(|value| name(value))
            .collect::<Vec<_>>()
            .join(", ");
        parts.push(shared_fill(
            "gui.model.reads",
            "Reads {list}",
            &[("list", &list)],
        ));
    }
    if !output.is_empty() {
        let list = output
            .iter()
            .map(|value| name(value))
            .collect::<Vec<_>>()
            .join(", ");
        parts.push(shared_fill(
            "gui.model.writes",
            "Writes {list}",
            &[("list", &list)],
        ));
    }
    parts.join(" \u{b7} ")
}

pub(super) fn model_tags(
    key: String,
    capabilities: &[String],
    input_modalities: &[String],
    output_modalities: &[String],
    context_window: Option<u64>,
) -> Option<El> {
    let mut tags = row().key(key.clone()).center_y().gap(5.0).shrink();
    let mut drawn = 0;
    for (capability, icon, label_key, fallback) in MODEL_TAG_ORDER {
        if !capabilities.iter().any(|value| value == capability) {
            continue;
        }
        let label = shared_word(label_key, fallback);
        tags = tags.child(
            el().key(format!("{key}-{capability}"))
                .role("img")
                .label(label.clone())
                .help(label)
                .shrink()
                .child(glyph(icon, 13.0, FAINT)),
        );
        drawn += 1;
    }
    if let Some(window) = context_window.filter(|window| *window > 0) {
        let help = shared_fill(
            "gui.model.context_window",
            "{tokens} tokens of context",
            &[("tokens", &window.to_string())],
        );
        tags = tags.child(
            el().key(format!("{key}-window"))
                .h(17.0)
                .px(4.0)
                .center()
                .radius(4.0)
                .border_sides([1.0; 4], color(RULE))
                .help(help)
                .child(
                    text(context_label(window))
                        .font(TextStyle::new(10.0, 450.0).mono().lh(15.0))
                        .color(color(FAINT)),
                ),
        );
        drawn += 1;
    }
    if drawn == 0 {
        return None;
    }
    let sentence = modality_sentence(input_modalities, output_modalities);
    if !sentence.is_empty() {
        tags = tags.help(sentence);
    }
    Some(tags)
}

fn provider_model_tags(provider: &ProviderModels, model: &str) -> Option<El> {
    let facts = provider.model_labels.get(model)?;
    model_tags(
        format!("model-tags-{}-{model}", provider.slug),
        &facts.capabilities,
        &facts.input_modalities,
        &facts.output_modalities,
        facts.context_window,
    )
}

fn candidate_model_tags(candidate: &crate::protocol::ModelCandidate) -> Option<El> {
    model_tags(
        format!("model-tags-{}", candidate.id),
        &candidate.capabilities,
        &candidate.input_modalities,
        &candidate.output_modalities,
        candidate.context_window,
    )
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
    let mut panel = glass_panel(
        col()
            .key(if role_mode {
                "role-picker"
            } else {
                "model-picker"
            })
            .role("dialog")
            .label(panel_title)
            .gap(0.0)
            .radius(12.0),
    )
    .transition(appear());
    panel = if role_mode {
        panel.w(340.0)
    } else {
        panel.w_full()
    };
    panel = panel.child(find_row.border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT)));
    let mut models = col()
        .key(if role_mode {
            "role-model-list"
        } else {
            "model-list"
        })
        .w_full()
        .max_h(300.0)
        .scroll(ScrollSpec::default())
        .pt(4.0)
        .px(6.0)
        .pb(6.0)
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
                .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT));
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
                    .help(
                        model_tags::model_facts(provider.model_labels.get(&model))
                            .map(|facts| facts.help)
                            .unwrap_or_else(|| model.clone()),
                    )
                    .checked(mark)
                    .focusable(true)
                    .w_full()
                    .h(30.0)
                    .px(10.0)
                    .center_y()
                    .gap(8.0)
                    .radius(7.0)
                    .hover_fill(color(ROW_HOVER))
                    .child(
                        plain(label_text, 13.0, 450.0, TEXT)
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    );
                if let Some(tags) = provider_model_tags(provider, &model) {
                    item = item.child(tags);
                }
                item = item.child(plain(provider.name.clone(), 11.0, 450.0, FAINT));
                if mark {
                    item = item.child(plain("\u{2713}", 12.0, 500.0, WARM));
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
                .help(
                    model_tags::model_facts(provider.model_labels.get(&model))
                        .map(|facts| facts.help)
                        .unwrap_or_else(|| model.clone()),
                )
                .checked(mark)
                .focusable(!state.roles_busy && !state.model_busy)
                .disabled(state.roles_busy || state.model_busy)
                .w_full()
                .h(30.0)
                .px(10.0)
                .center_y()
                .gap(8.0)
                .radius(7.0)
                .hover_fill(color(ROW_HOVER))
                .child(
                    plain(label_text, 13.0, 450.0, TEXT)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                );
            if let Some(tags) = provider_model_tags(provider, &model) {
                item = item.child(tags);
            }
            if mark {
                item = item.child(plain("\u{2713}", 12.0, 500.0, WARM));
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
                    .hover_fill(color(ROW_HOVER))
                    .child(plain(label_text, 12.0, 400.0, FAINT))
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
                .h(30.0)
                .px(10.0)
                .center_y()
                .gap(8.0)
                .radius(7.0)
                .hover_fill(color(ROW_HOVER))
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
            let ranked = state
                .tier_options
                .iter()
                .all(|option| matches!(option.id.as_str(), "medium" | "high" | "max"));
            let heading = if ranked {
                "gui.tier.title"
            } else {
                "gui.tier.mode"
            };
            let in_force = state
                .tier_mode
                .as_deref()
                .is_some_and(|mode| matches!(mode, "medium" | "high" | "max"));
            let note = if in_force {
                shared_word(
                    "gui.tier.scope",
                    "The tier the sub-agents this session dispatches run at. This session only.",
                )
            } else {
                shared_word(
                    "gui.tier.mode_scope",
                    "This is a deployment's own mode, not a built-in tier, so it is not passed on to sub-agents.",
                )
            };
            let mut head = row()
                .grow(1.0)
                .center_y()
                .gap(4.0)
                .child(shared_plain(heading, "Mode", 11.5, 450.0, FAINT).grow(1.0));
            if !note.is_empty() {
                head = head.child(
                    glyph(&icons::INFO, 12.0, FAINT)
                        .key("tier-help")
                        .role("img")
                        .label(note.clone())
                        .help(note),
                );
            }
            panel = panel.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .px(12.0)
                    .py(6.0)
                    .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
                    .child(head)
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
            let now_name = match state.effort_default.as_deref().filter(|id| !id.is_empty()) {
                Some(id) => effort_label(id),
                None => shared_word("gui.effort.provider", "the provider's own default"),
            };
            let note = format!(
                "{} {} {}",
                shared_word(
                    "gui.effort.scope",
                    "How much the model thinks before each answer, for this session only. Sub-agents are not affected.",
                ),
                shared_fill(
                    "gui.effort.now",
                    "Default follows the global setting, which is {name} right now.",
                    &[("name", &now_name)],
                ),
                shared_word(
                    "gui.effort.kept",
                    "A pick the current model does not offer is kept, and the provider's own default runs until a model offers it.",
                )
            );
            panel = panel.child(
                col()
                    .w_full()
                    .gap(6.0)
                    .px(12.0)
                    .py(6.0)
                    .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
                    .child(
                        row()
                            .w_full()
                            .center_y()
                            .gap(4.0)
                            .child(
                                shared_plain(
                                    "gui.effort.title",
                                    "Reasoning effort",
                                    11.5,
                                    450.0,
                                    FAINT,
                                )
                                .grow(1.0),
                            )
                            .child(
                                glyph(&icons::INFO, 12.0, FAINT)
                                    .key("effort-help")
                                    .role("img")
                                    .label(note.clone())
                                    .help(note),
                            ),
                    )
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
                .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
                .child(
                    row()
                        .key("model-picker-manage")
                        .role("button")
                        .label(manage.clone())
                        .focusable(true)
                        .px(2.0)
                        .py(1.0)
                        .radius(4.0)
                        .child(plain(manage, 11.5, 400.0, GOLD))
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

fn settings_seg_button(
    key: String,
    title: String,
    selected: bool,
    right_border: bool,
    busy: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let mut button = row()
        .key(key)
        .role("button")
        .label(title.clone())
        .checked(selected)
        .focusable(!busy)
        .disabled(busy)
        .h(22.0)
        .px(10.0)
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
                .font(TextStyle::new(12.0, if selected { 500.0 } else { 400.0 }).lh(18.0))
                .color(color(if selected { SET_INK } else { SET_MUTED })),
        );
    if selected {
        button = button.box_shadow(shadow(1.0, 2.0, 0.0, Color::srgb_u8(0, 0, 0).alpha(0.06)));
    }
    button.on_press(action)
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
        .pl(4.0)
        .pr(8.0)
        .py(3.0)
        .mt(5.0)
        .radius(6.0)
        .hover_fill(color(SET_RULE_SOFT))
        .child(glyph(
            if open {
                &icons::CHEVRON_DOWN
            } else {
                &icons::CHEVRON_RIGHT
            },
            11.0,
            SET_MUTED,
        ))
        .child(
            text(label)
                .font(TextStyle::new(13.0, 400.0).lh(17.0))
                .color(color(SET_MUTED)),
        );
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
                summary = summary.child(
                    text("\u{b7}")
                        .font(TextStyle::new(13.0, 400.0).lh(17.0))
                        .color(color(SET_FAINT))
                        .px(6.0),
                );
            }
            summary = summary.child(
                row()
                    .center_y()
                    .gap(0.0)
                    .shrink()
                    .min_w(0.0)
                    .child(
                        text(shared_word(key, fallback))
                            .font(TextStyle::new(13.0, 400.0).lh(17.0))
                            .color(color(SET_FAINT))
                            .mr(3.0)
                            .shrink()
                            .truncate(),
                    )
                    .child(
                        text(value)
                            .font(TextStyle::new(13.0, 400.0).lh(17.0))
                            .color(color(SET_INK))
                            .shrink()
                            .truncate(),
                    ),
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
    let mut content = col().w_full().min_w(0.0).gap(0.0);
    let label = |key: &str, fallback: &str| {
        shared_plain(key, fallback, 13.0, 400.0, SET_MUTED)
            .grow(1.0)
            .min_w(0.0)
    };
    let mut effort_row = row().w_full().min_h(34.0).center_y().gap(14.0).py(1.0);
    effort_row = effort_row.child(label("gui.settings.roles.effort", "Reasoning effort"));
    let mut seg = row()
        .h(28.0)
        .padding(2.0)
        .gap(2.0)
        .radius(8.0)
        .border_sides([1.0; 4], color(SET_RULE))
        .fill(color(SET_RAIL_2))
        .clip_rounded(8.0);
    let efforts = [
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
    ];
    for (index, (id, key, fallback, key_suffix)) in efforts.into_iter().enumerate() {
        let selected = effort == id;
        let title = shared_word(key, fallback);
        let value = (!id.is_empty()).then(|| id.to_owned());
        seg = seg.child(settings_seg_button(
            format!("chat-effort-{key_suffix}"),
            title,
            selected,
            index + 1 < efforts.len(),
            busy,
            move |s: &mut State| s.set_chat_effort(value.as_deref()),
        ));
    }
    effort_row = effort_row.child(seg);
    content = content.child(effort_row);
    let times_unit = shared_word("gui.settings.roles.times", "times");
    if unbounded {
        content = content.child(
            row()
                .key("chat-iters-unbounded")
                .w_full()
                .min_h(34.0)
                .center_y()
                .gap(14.0)
                .py(1.0)
                .child(label("gui.settings.roles.iterations", "Tool iteration cap"))
                .child(
                    text(shared_word(
                        "gui.settings.roles.iterations_unbounded",
                        "No cap",
                    ))
                    .font(TextStyle::new(12.0, 400.0).mono().lh(18.0))
                    .color(color(SET_MUTED)),
                ),
        );
        content = content.child(
            text(shared_word(
                "gui.settings.roles.iterations_unbounded_note",
                "Edit maxToolIterations in config.json to set a cap",
            ))
            .font(TextStyle::new(13.0, 400.0).lh(20.15))
            .color(color(SET_FAINT))
            .wrap_anywhere(),
        );
    } else {
        let dec_title = shared_word("gui.settings.less", "Less");
        let inc_title = shared_word("gui.settings.more", "More");
        let stepper = row()
            .h(28.0)
            .radius(8.0)
            .border_sides([1.0; 4], color(SET_RULE))
            .clip_rounded(8.0)
            .child(
                row()
                    .key("chat-iters-dec")
                    .role("button")
                    .label(dec_title)
                    .focusable(!busy)
                    .disabled(busy)
                    .w(24.0)
                    .h(26.0)
                    .center()
                    .fill(color(SET_PAPER_2))
                    .child(
                        text("\u{2212}")
                            .font(TextStyle::new(13.0, 500.0).lh(18.0))
                            .color(color(SET_MUTED)),
                    )
                    .on_press(|s: &mut State| s.bump_chat_iterations(-1)),
            )
            .child(
                row()
                    .key("chat-iters-value")
                    .h(26.0)
                    .min_w(52.0)
                    .px(4.0)
                    .center()
                    .child(
                        text(format!("{iters} {times_unit}"))
                            .font(TextStyle::new(12.0, 400.0).mono().lh(18.0))
                            .color(color(SET_INK)),
                    ),
            )
            .child(
                row()
                    .key("chat-iters-inc")
                    .role("button")
                    .label(inc_title)
                    .focusable(!busy)
                    .disabled(busy)
                    .w(24.0)
                    .h(26.0)
                    .center()
                    .fill(color(SET_PAPER_2))
                    .child(
                        text("+")
                            .font(TextStyle::new(13.0, 500.0).lh(18.0))
                            .color(color(SET_MUTED)),
                    )
                    .on_press(|s: &mut State| s.bump_chat_iterations(1)),
            );
        content = content.child(
            row()
                .w_full()
                .min_h(34.0)
                .center_y()
                .gap(14.0)
                .py(1.0)
                .child(label("gui.settings.roles.iterations", "Tool iteration cap"))
                .child(stepper),
        );
    }
    let mut context_row = row()
        .w_full()
        .min_h(34.0)
        .center_y()
        .gap(14.0)
        .py(1.0)
        .child(label("gui.settings.roles.ctx", "Context window"));
    let mut controls = row().center_y().gap(10.0).flex_wrap();
    let pending = pin.is_none() && state.chat_ctx_pending;
    let fixed_title = shared_word("gui.settings.roles.ctx_fixed", "Fixed at");
    if pin.is_some() || pending {
        let input = text_input(
            &state.role_context_input,
            TextStyle::new(12.0, 450.0).mono().lh(18.0),
        )
        .key("chat-context-input")
        .label(fixed_title)
        .w(104.0)
        .h(28.0)
        .px(9.0)
        .radius(8.0)
        .fill(color(SET_PAPER))
        .border_sides([1.0; 4], color(SET_CONTROL))
        .color(color(SET_INK))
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
        controls = controls.child(
            text("tok")
                .font(TextStyle::new(12.0, 400.0).lh(18.0))
                .color(color(SET_MUTED)),
        );
    } else {
        let text_value = match window {
            Some(window) => format!("{} tok", format_token_count(window)),
            None => shared_word("gui.settings.roles.ctx_unknown", "Unknown for this model"),
        };
        controls = controls.child(
            row().key("chat-context-value").child(
                text(text_value)
                    .font(TextStyle::new(12.0, 400.0).mono().lh(18.0))
                    .color(color(SET_MUTED)),
            ),
        );
    }
    let mut modes = row()
        .h(28.0)
        .padding(2.0)
        .gap(2.0)
        .radius(8.0)
        .border_sides([1.0; 4], color(SET_RULE))
        .fill(color(SET_RAIL_2))
        .clip_rounded(8.0);
    let modes_opts = [
        ("auto", "gui.settings.roles.ctx_auto", "Follow the model"),
        ("pin", "gui.settings.roles.ctx_pin", "Fixed"),
    ];
    for (index, (id, key, fallback)) in modes_opts.into_iter().enumerate() {
        let selected = if id == "auto" {
            pin.is_none()
        } else {
            pin.is_some()
        };
        let title = shared_word(key, fallback);
        let id_owned = id.to_owned();
        modes = modes.child(settings_seg_button(
            format!("chat-context-{id}"),
            title,
            selected,
            index + 1 < modes_opts.len(),
            busy,
            move |s: &mut State| s.pick_chat_context_mode(&id_owned),
        ));
    }
    controls = controls.child(modes);
    context_row = context_row.child(controls);
    content = content.child(context_row);
    if let (Some(pin), Some(window)) = (pin, window)
        && pin > window
    {
        content = content.child(
            row().w_full().justify_end().pb(4.0).child(
                text(shared_fill(
                    "gui.settings.roles.ctx_over",
                    "Above this model's {n}",
                    &[("n", &format_token_count(window))],
                ))
                .font(TextStyle::new(12.0, 400.0).lh(18.0))
                .color(color(CLAY)),
            ),
        );
    }
    let rail = el()
        .w(2.0)
        .mt(2.0)
        .mb(14.0)
        .radius(2.0)
        .fill(color(SET_FAINT))
        .opacity(0.45);
    row()
        .key("chat-params")
        .w_full()
        .pl(15.0)
        .pr(15.0)
        .pb(12.0)
        .gap(14.0)
        .child(rail)
        .child(content)
}

pub(super) fn role_label(state: &State, role: &str) -> El {
    let mut title_row = row().center_y().gap(7.0).child(shared_plain(
        role_key(role),
        role_name(role),
        14.0,
        600.0,
        SET_INK,
    ));
    if role_optional(role)
        && !(state.onboard_open && state.onboard_step == 3 && role == "embedding")
    {
        title_row = title_row.child(
            text(shared_word("gui.settings.roles.optional", "Optional"))
                .key(format!("role-optional-{role}"))
                .font(TextStyle::new(11.0, 600.0).lh(15.0))
                .color(color(SET_MUTED))
                .px(5.0)
                .radius(4.0)
                .fill(color(SET_PAPER_2)),
        );
    }
    let mut left = col().grow(1.0).min_w(0.0).gap(0.0).child(title_row).child(
        text(shared_word(role_use_key(role), role_use(role)))
            .font(TextStyle::new(13.0, 400.0).lh(18.85))
            .color(color(SET_FAINT))
            .mt(2.0)
            .wrap_anywhere(),
    );
    if role == "chat" {
        left = left.child(chat_params_disc(state));
    }
    left
}

pub(super) fn role_control(state: &State, role: &str, value: Option<&RoleValue>) -> El {
    role_control_in(state, role, value, false)
}

pub(super) fn role_control_in(
    state: &State,
    role: &str,
    value: Option<&RoleValue>,
    tools_detail: bool,
) -> El {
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
            .border_sides([1.0; 4], color(SET_RULE))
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
                    plain(value.model.clone(), 13.0, 400.0, SET_MUTED)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(
                    plain(
                        role_provider_name(state, &value.provider),
                        12.0,
                        400.0,
                        SET_FAINT,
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
                SET_MUTED,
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
        let text_value = shared_word(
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
            .border_sides([1.0; 4], color(SET_RULE))
            .child(plain(text_value.clone(), 13.0, 400.0, SET_MUTED).truncate());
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
        } else if tools_detail && role_everos_section(role).is_some() {
            (
                "gui.skillsTools.tools.role_no_vendor",
                "No connected vendor serves this role",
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
            .radius(8.0)
            .border_sides([1.0; 4], color(SET_RULE))
            .hover_border(color(SET_ACCENT))
            .clip_rounded(8.0)
            .child(
                row()
                    .key(format!("role-connect-{role}"))
                    .w_full()
                    .min_w(0.0)
                    .h(28.0)
                    .role("button")
                    .label(label.clone())
                    .focusable(!state.roles_busy)
                    .disabled(state.roles_busy)
                    .pl(10.0)
                    .pr(8.0)
                    .center_y()
                    .gap(7.0)
                    .grow(1.0)
                    .child(
                        shared_plain(key, fallback, 13.0, 400.0, SET_MUTED)
                            .grow(1.0)
                            .min_w(0.0)
                            .shrink()
                            .truncate(),
                    )
                    .child(plain("\u{203a}", 12.0, 500.0, SET_FAINT))
                    .on_press(move |s: &mut State| s.connect_role_provider(&role_owned)),
            );
    }
    let dim = value.is_none();
    let clearable = role_clearable(state, role);
    let show_clear = clearable
        && (state.role_pill_hover.as_deref() == Some(role)
            || state.role_pill_focus.as_deref() == Some(role));
    let change_title = shared_fill(
        "gui.settings.roles.change",
        "Change the {role} model",
        &[("role", &name)],
    );
    let role_pick = role.to_owned();
    let mut pill = row()
        .key(format!("role-pill-wrap-{role}"))
        .w(320.0)
        .h(30.0)
        .radius(8.0)
        .fill(if dim {
            Color::TRANSPARENT
        } else {
            color(SET_PAPER)
        })
        .border_sides([1.0; 4], color(SET_RULE))
        .hover_border(color(SET_ACCENT))
        .clip_rounded(8.0)
        .on_hover_change({
            let role = role.to_owned();
            move |s: &mut State, over: bool, _| {
                if over {
                    s.role_pill_hover = Some(role.clone());
                } else if s.role_pill_hover.as_deref() == Some(role.as_str()) {
                    s.role_pill_hover = None;
                }
            }
        })
        .on_focus_within_change({
            let role = role.to_owned();
            move |s: &mut State, within: bool, _| {
                if within {
                    s.role_pill_focus = Some(role.clone());
                } else if s.role_pill_focus.as_deref() == Some(role.as_str()) {
                    s.role_pill_focus = None;
                }
            }
        })
        .child({
            let mut open_button = row()
                .key(format!("role-pill-{role}"))
                .role("button")
                .label(change_title)
                .focusable(!state.roles_busy)
                .disabled(state.roles_busy)
                .grow(1.0)
                .min_w(0.0)
                .h(28.0)
                .pl(10.0)
                .pr(if show_clear { 31.0 } else { 8.0 })
                .center_y()
                .gap(7.0);
            open_button = open_button.child(if let Some(value) = value {
                plain(value.model.clone(), 13.0, 600.0, SET_INK)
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
                shared_plain(key, fallback, 13.0, 400.0, SET_MUTED)
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate()
            });
            if let Some(value) = value {
                open_button = open_button.child(
                    plain(
                        role_provider_name(state, &value.provider),
                        12.0,
                        400.0,
                        SET_FAINT,
                    )
                    .max_w(144.0)
                    .truncate(),
                );
            }
            if !show_clear {
                open_button = open_button.child(
                    el().w(14.0).center().child(
                        text("\u{2304}")
                            .font(TextStyle::new(11.0, 400.0).lh(14.0))
                            .color(color(SET_FAINT)),
                    ),
                );
            }
            let focus_key = format!("role-pill-{role}");
            open_button.on_press(move |s: &mut State, tx: &mut rune::Tx| {
                tx.focus(focus_key.clone(), true);
                s.open_role_picker(&role_pick);
            })
        });
    if show_clear {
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
                .absolute(288.0, 0.0)
                .w(30.0)
                .h(28.0)
                .center()
                .fill(color(SET_PAPER))
                .child(
                    text("\u{d7}")
                        .font(TextStyle::new(14.0, 400.0).lh(14.0))
                        .color(color(SET_FAINT)),
                )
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
        .gap(14.0)
        .px(15.0)
        .py(11.0)
        .child(role_label(state, role))
        .child(role_control(state, role, value.as_ref()))
}

pub(super) fn roles_page(state: &State) -> El {
    let mut panel = col()
        .key("settings-roles-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .pt(18.0)
        .pl(20.0)
        .pr(20.0)
        .pb(26.0)
        .gap(16.0);
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 400.0, ERROR).wrap_anywhere());
    }
    if let Some(status) = &state.roles_status {
        panel = panel.child(
            row()
                .key("roles-error")
                .role("alert")
                .px(15.0)
                .pb(9.0)
                .child(
                    text(status.clone())
                        .font(TextStyle::new(13.0, 400.0).lh(18.0))
                        .color(color(CLAY))
                        .wrap_anywhere(),
                ),
        );
    }
    let mut list = col()
        .key("settings-roles")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .gap(16.0);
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
            .radius(10.0)
            .fill(color(SET_PAPER_2))
            .border_sides([1.0; 4], color(SET_RULE))
            .clip_rounded(10.0)
            .child(
                row()
                    .w_full()
                    .px(15.0)
                    .pt(12.0)
                    .pb(10.0)
                    .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE_SOFT))
                    .child(shared_plain(title_key, fallback, 14.0, 600.0, SET_INK)),
            );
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

pub(super) fn settings_overlays(state: &State, width: f32) -> Vec<El> {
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
                layer.push(pop_overlay(provider_sheet(state, provider, width)));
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
            color(SET_PAPER_2)
        } else {
            Color::TRANSPARENT
        })
        .child(provider_mark(state, &provider.name, &provider.slug, 20.0))
        .child(
            plain(
                provider.name.clone(),
                14.0,
                if selected { 600.0 } else { 400.0 },
                SET_INK,
            )
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
        );
    if !selected {
        item = item.hover_fill(color(SET_RAIL_2));
    }
    if current == provider.slug {
        item = item.child(
            plain(
                shared_word("gui.model.is_default", "Default"),
                11.0,
                400.0,
                SET_ACCENT,
            )
            .key(format!("provider-default-{}", provider.slug))
            .shrink()
            .px(6.0)
            .py(1.0)
            .radius(99.0)
            .border_sides([1.0; 4], color(SET_RULE)),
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
    let mut panel = glass_panel(
        col()
            .key("provider-filter-menu")
            .role("menu")
            .label(title)
            .w(178.0)
            .padding(5.0)
            .gap(0.0)
            .radius(12.0),
    );
    for filter in ProvFilter::ALL {
        let selected = state.prov_filt == filter;
        let title = shared_word(filter.key(), filter.fallback());
        let mut row_el = row()
            .key(format!("provider-filter-{}", filter.id()))
            .role("menuitemradio")
            .label(title.clone())
            .checked(selected)
            .focusable(true)
            .h(31.0)
            .pl(26.0)
            .pr(11.0)
            .center_y()
            .w_full()
            .radius(8.0)
            .hover_fill(color(ROW_HOVER));
        if selected {
            row_el = row_el.child(
                el().key(format!("provider-filter-tick-{}", filter.id()))
                    .absolute(10.0, 0.0)
                    .h_full()
                    .center()
                    .child(
                        text("\u{2713}")
                            .font(TextStyle::new(11.0, 400.0).lh(14.0))
                            .color(color(WARM)),
                    ),
            );
        }
        row_el = row_el
            .child(plain(title, 13.0, 400.0, TEXT).grow(1.0).truncate())
            .on_press(move |s: &mut State| {
                s.prov_filt = filter;
                s.prov_filt_open = false;
            });
        panel = panel.child(row_el);
    }
    panel.anchored(
        "provider-filter-toggle",
        rune::Side::Bottom,
        rune::Align::Start,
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
    probe_note_keyed(state, slug, "provider-probe-note", "provider-probe-recheck")
}

pub(super) fn probe_note_keyed(
    state: &State,
    slug: &str,
    note_key: &str,
    recheck_key: &str,
) -> Option<El> {
    let busy = state.provider_probe_busy.as_deref() == Some(slug);
    if busy {
        return Some(
            row().key(note_key.to_owned()).center_y().gap(8.0).child(
                text(shared_word(
                    "gui.settings.providers.probe_checking",
                    "Testing\u{2026}",
                ))
                .font(TextStyle::new(13.0, 400.0).lh(18.0))
                .color(color(SET_FAINT)),
            ),
        );
    }
    let probe = state.provider_probes.get(slug)?;
    let tone = probe_tone(probe);
    let ink = match tone {
        "ok" => GREEN,
        "muted" => SET_FAINT,
        _ => CLAY,
    };
    let again = !matches!(
        probe.status.as_str(),
        "valid" | "no_probe_endpoint" | "key_unchecked"
    );
    let mut label = text(probe_text(probe))
        .font(TextStyle::new(13.0, 400.0).lh(18.0))
        .color(color(ink))
        .wrap_anywhere();
    if let Some(error) = probe.error.as_deref().filter(|error| !error.is_empty()) {
        label = label.help(error.to_owned());
    }
    let mut note = row()
        .key(note_key.to_owned())
        .center_y()
        .gap(8.0)
        .child(label);
    if again {
        let title = shared_word("gui.settings.providers.probe_recheck", "Check again");
        let slug = slug.to_owned();
        note = note.child(
            row()
                .key(recheck_key.to_owned())
                .role("button")
                .label(title.clone())
                .focusable(true)
                .child(
                    text(title)
                        .font(TextStyle::new(13.0, 400.0).lh(18.0))
                        .color(color(SET_ACCENT)),
                )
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
        (SET_MUTED, SET_FAINT)
    };
    row()
        .key("provider-state")
        .center_y()
        .gap(6.0)
        .pt(5.0)
        .child(el().size(6.0, 6.0).radius(3.0).fill(color(dot)))
        .child(shared_plain(key, fallback, 13.0, 400.0, ink))
}

pub(super) fn provider_key_link(url: String) -> El {
    let title = shared_word("gui.settings.get_key", "Get a key");
    row()
        .key("provider-key-link")
        .role("button")
        .label(title.clone())
        .focusable(true)
        .center_y()
        .gap(5.0)
        .radius(5.0)
        .child(
            text(title)
                .font(TextStyle::new(13.0, 400.0).lh(18.0))
                .color(color(LINK)),
        )
        .child(glyph(&icons::LINK_SQUARE, 13.0, LINK))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&url, tx))
}

pub(super) fn provider_base_input(state: &State, placeholder: &str) -> El {
    text_input(
        &state.provider_base,
        TextStyle::new(14.0, 450.0).mono().lh(20.0),
    )
    .key("provider-base")
    .label(shared_word(
        "gui.settings.providers.base",
        "Service address",
    ))
    .grow(1.0)
    .min_w(0.0)
    .h(32.0)
    .px(10.0)
    .color(color(SET_INK))
    .placeholder(placeholder.to_owned(), color(SET_MUTED))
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
            false,
            !state.provider_busy,
            State::reset_provider_base,
        ));
    }
    let mut head = row().center_y().gap(10.0).mb(8.0).child(shared_plain(
        label_key,
        label_fallback,
        14.0,
        600.0,
        SET_INK,
    ));
    if let Some((sub_key, sub_fallback)) = sub_key {
        head = head.child(shared_plain(sub_key, sub_fallback, 12.0, 400.0, SET_FAINT));
    }
    col()
        .w_full()
        .mt(14.0)
        .gap(0.0)
        .child(head)
        .child(input_row)
}

pub(super) fn provider_sec(
    label_key: &str,
    label_fallback: &str,
    sub: Option<(&str, &str)>,
    body: El,
) -> El {
    provider_sec_at(19.0, label_key, label_fallback, sub, body)
}

pub(super) fn provider_sec_tight(
    label_key: &str,
    label_fallback: &str,
    sub: Option<(&str, &str)>,
    body: El,
) -> El {
    provider_sec_at(14.0, label_key, label_fallback, sub, body)
}

fn provider_sec_at(
    margin_top: f32,
    label_key: &str,
    label_fallback: &str,
    sub: Option<(&str, &str)>,
    body: El,
) -> El {
    let mut head = row().center_y().gap(10.0).mb(8.0).child(shared_plain(
        label_key,
        label_fallback,
        14.0,
        600.0,
        SET_INK,
    ));
    if let Some((sub_key, sub_fallback)) = sub {
        head = head.child(shared_plain(sub_key, sub_fallback, 12.0, 400.0, SET_FAINT));
    }
    col()
        .w_full()
        .mt(margin_top)
        .gap(0.0)
        .child(head)
        .child(body)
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
    let mut name =
        row()
            .center_y()
            .gap(7.0)
            .child(plain(provider.name.clone(), 16.0, 600.0, SET_INK));
    if let Some(link) = link {
        let name_label = provider.name.clone();
        name = name.child(
            row()
                .key("provider-site-link")
                .role("button")
                .label(name_label)
                .focusable(true)
                .center_y()
                .gap(2.0)
                .radius(3.0)
                .child(glyph(&icons::LINK_SQUARE, 13.0, LINK))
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
    let mut conn = col().w_full().gap(0.0);
    if kind == "oauth" {
        let mut account = row().w_full().center_y().gap(8.0);
        if provider.authenticated {
            account = account.child(
                text(shared_word(
                    "gui.settings.providers.authorized",
                    "Authorized",
                ))
                .font(TextStyle::new(13.0, 400.0).mono().lh(18.0))
                .color(color(SET_MUTED)),
            );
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
            false,
            !state.provider_busy,
            State::start_provider_oauth,
        ));
        if let Some(oauth) = state
            .provider_oauth
            .as_ref()
            .filter(|oauth| oauth.slug == provider.slug)
        {
            if oauth.expired {
                account = account.child(
                    text(shared_word(
                        "gui.settings.providers.oauth_expired",
                        "The code expired before the sign-in finished. Start again.",
                    ))
                    .font(TextStyle::new(13.0, 400.0).mono().lh(18.0))
                    .color(color(CLAY)),
                );
            } else {
                account = account.child(
                    text(shared_fill(
                        "gui.settings.providers.oauth_code",
                        "Enter code {code} at",
                        &[("code", &oauth.code)],
                    ))
                    .key("provider-oauth-code")
                    .font(TextStyle::new(13.0, 400.0).mono().lh(18.0))
                    .color(color(SET_MUTED)),
                );
                let uri = oauth.uri.clone();
                let link_uri = uri.clone();
                account = account.child(
                    row()
                        .key("provider-oauth-link")
                        .role("button")
                        .label(uri.clone())
                        .focusable(true)
                        .child(
                            text(uri)
                                .font(TextStyle::new(13.0, 400.0).mono().lh(18.0))
                                .color(color(LINK)),
                        )
                        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                            s.open_link(&link_uri, tx)
                        }),
                );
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
            row().w_full().child(
                text(shared_word(
                    "gui.settings.providers.subscription",
                    "Subscription",
                ))
                .font(TextStyle::new(13.0, 400.0).mono().lh(18.0))
                .color(color(SET_MUTED)),
            ),
        ));
        return conn;
    }
    if base_place == Some("above") {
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
                false,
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
        let mut label_row = row().center_y().gap(10.0).mb(8.0);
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
            SET_INK,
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
        let field = text_input(
            &state.provider_key,
            TextStyle::new(14.0, 450.0).mono().lh(20.0),
        )
        .key("provider-key")
        .label(shared_word("gui.settings.providers.api_key", "API key"))
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .px(10.0)
        .color(color(SET_INK))
        .placeholder(placeholder, color(SET_MUTED))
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
            .size(22.0, 22.0)
            .center()
            .radius(6.0)
            .hover_fill(color(SET_PAPER_2))
            .child(glyph(
                eye_icon,
                15.0,
                if state.provider_visible {
                    SET_ACCENT
                } else {
                    SET_FAINT
                },
            ))
            .on_press(State::toggle_provider_key_visibility);
        let field_row = row()
            .grow(1.0)
            .min_w(0.0)
            .center_y()
            .radius(CTL_R)
            .fill(color(SET_PAPER))
            .border_sides([1.0; 4], color(SET_CONTROL))
            .child(field)
            .child(eye.mr(6.0));
        let mut key_row = row().w_full().center_y().gap(6.0).child(field_row);
        if needs_key {
            key_row = key_row.child(act_st_button(
                "provider-save",
                &btn_label,
                StButtonStyle::Normal,
                false,
                !state.provider_busy,
                State::save_key,
            ));
        } else {
            key_row = key_row.child(act_st_button(
                "provider-save",
                &shared_word("gui.settings.update", "Update"),
                StButtonStyle::Ghost,
                false,
                !state.provider_busy,
                State::save_key,
            ));
        }
        conn = conn.child(
            col()
                .w_full()
                .mt(19.0)
                .gap(0.0)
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
                .child(
                    text(title)
                        .font(TextStyle::new(13.0, 400.0).lh(18.0))
                        .color(color(SET_ACCENT)),
                )
                .on_press(move |s: &mut State| s.recheck_provider(&slug))
        };
        conn = conn.child(row().w_full().mt(-4.0).mb(10.0).child(line));
    }
    if base_place == Some("alone") {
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
                false,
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
        let deploy = text_input(
            &state.provider_deploy,
            TextStyle::new(14.0, 450.0).mono().lh(20.0),
        )
        .key("provider-deployment")
        .label(shared_word(
            "gui.settings.providers.deployment",
            "Deployment",
        ))
        .w_full()
        .h(32.0)
        .px(10.0)
        .color(color(SET_INK))
        .placeholder(
            shared_word(
                "gui.settings.providers.deployment_ph",
                "Leave empty when it equals the model ID",
            ),
            color(SET_MUTED),
        )
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_deploy)
        .on_submit(|s: &mut State, _| s.commit_provider_deployment())
        .on_focus_lost(|s: &mut State, _| s.commit_provider_deployment());
        conn = conn.child(provider_sec_tight(
            "gui.settings.providers.deployment",
            "Deployment",
            None,
            field_shell(deploy),
        ));
        let version = text_input(
            &state.provider_version,
            TextStyle::new(14.0, 450.0).mono().lh(20.0),
        )
        .key("provider-api-version")
        .label(shared_word(
            "gui.settings.providers.api_version",
            "API version",
        ))
        .w_full()
        .h(32.0)
        .px(10.0)
        .color(color(SET_INK))
        .placeholder("2024-10-21".to_owned(), color(SET_MUTED))
        .disabled(state.provider_busy)
        .on_edit(|s: &mut State| &mut s.provider_version)
        .on_submit(|s: &mut State, _| s.commit_provider_version())
        .on_focus_lost(|s: &mut State, _| s.commit_provider_version());
        conn = conn.child(provider_sec_tight(
            "gui.settings.providers.api_version",
            "API version",
            None,
            field_shell(version),
        ));
    }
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
        .h(32.0)
        .px(13.0)
        .min_w(if crate::i18n::is_chinese() {
            64.0
        } else {
            88.0
        })
        .center()
        .radius(8.0)
        .border_sides([1.0; 4], color(SET_RULE))
        .hover_border(color(SET_ACCENT))
        .hover_fill(color(SET_PAPER_2))
        .child(
            text(add_title)
                .font(TextStyle::new(13.0, 400.0).lh(18.0))
                .color(color(SET_MUTED)),
        )
        .on_press(move |s: &mut State| s.open_provider_sheet(&slug));
    let head = row()
        .w_full()
        .center_y()
        .justify_between()
        .gap(10.0)
        .mb(8.0)
        .child(
            shared_plain(
                "gui.settings.providers.models",
                "Models",
                14.0,
                600.0,
                SET_INK,
            )
            .grow(1.0),
        )
        .child(add);
    let listed = &provider.configured_models;
    let all_open = state.provider_models_all.as_deref() == Some(provider.slug.as_str());
    let shown: Vec<&String> = if all_open || listed.len() <= 8 {
        listed.iter().collect()
    } else {
        listed.iter().take(8).collect()
    };
    let mut chips = row().w_full().flex_wrap().gap(6.0);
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
                .pl(7.0)
                .pr(4.0)
                .py(2.0)
                .radius(6.0)
                .fill(color(SET_PAPER_2))
                .border_sides([1.0; 4], color(SET_RULE))
                .help(model_id.clone())
                .child(
                    plain(own, 13.0, 400.0, SET_MUTED)
                        .font(TextStyle::new(13.0, 400.0).mono().lh(18.0)),
                )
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
                        .child(
                            text("\u{d7}")
                                .font(TextStyle::new(13.0, 400.0).lh(14.0))
                                .color(color(SET_FAINT)),
                        )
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
                .hover_fill(color(SET_RAIL_2))
                .child(plain(more_label, 13.0, 400.0, SET_MUTED))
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
        chips = chips.child(
            shared_plain(
                "gui.settings.providers.no_models_yet",
                "No models yet. Use \"Add model\" to pick from this vendor's list, or type an ID.",
                13.0,
                400.0,
                SET_FAINT,
            )
            .px(0.0)
            .py(2.0),
        );
    }
    col().w_full().mt(19.0).gap(0.0).child(head).child(chips)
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
        .py(7.0)
        .fill(color(SET_PAPER))
        .child(
            plain(name.clone(), 12.0, 500.0, SET_INK)
                .font(TextStyle::new(12.0, 500.0).mono().lh(18.0))
                .min_w(120.0)
                .truncate(),
        )
        .child(
            plain(value, 12.0, 400.0, SET_FAINT)
                .font(TextStyle::new(12.0, 400.0).mono().lh(18.0))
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
                .hover_fill(color(SET_PAPER_2))
                .child(
                    text("\u{2715}")
                        .font(TextStyle::new(14.0, 400.0).lh(16.0))
                        .color(color(SET_FAINT)),
                )
                .on_press(on_remove),
        )
}

fn kv_list() -> El {
    col()
        .w_full()
        .gap(1.0)
        .radius(8.0)
        .fill(color(SET_RULE))
        .border_sides([1.0; 4], color(SET_RULE))
        .clip_rounded(8.0)
        .mb(8.0)
}

fn kv_input(edit: &TextEdit, key: &str, placeholder: String, secure: bool) -> El {
    let mut input = text_input(edit, TextStyle::new(14.0, 450.0).mono().lh(20.0))
        .key(key)
        .label(placeholder.clone())
        .grow(1.0)
        .min_w(110.0)
        .h(32.0)
        .px(9.0)
        .radius(CTL_R)
        .fill(color(SET_PAPER))
        .border_sides([1.0; 4], color(SET_RULE))
        .color(color(SET_INK))
        .placeholder(placeholder, color(SET_MUTED));
    if secure {
        input = input.secure();
    }
    col()
        .grow(1.0)
        .min_w(110.0)
        .radius(CTL_R)
        .fill(color(SET_PAPER))
        .border_sides([1.0; 4], color(SET_RULE))
        .child(input)
}

pub(super) fn provider_advanced(state: &State, provider: &ProviderModels) -> El {
    let slug = provider.slug.as_str();
    let open = state.provider_adv_open.as_deref() == Some(slug);
    let mut section = col().w_full().mt(19.0).gap(0.0);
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
            .gap(7.0)
            .center_y()
            .py(3.0)
            .mb(10.0)
            .radius(6.0)
            .child(glyph(toggle_icon, 11.0, SET_MUTED))
            .child(
                text(label)
                    .font(TextStyle::new(13.0, 400.0).lh(17.0))
                    .color(color(SET_MUTED)),
            )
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
    let mut header_body = col().w_full().gap(0.0);
    if !headers.is_empty() {
        let mut list = kv_list();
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
        let name_input = kv_input(
            &state.provider_header_name,
            "provider-header-name",
            shared_word(
                "gui.settings.providers.header_name_ph",
                "Name, e.g. APP-Code",
            ),
            false,
        )
        .on_edit(|s: &mut State| &mut s.provider_header_name)
        .on_submit(|s: &mut State, _| s.commit_provider_header_form());
        let value_input = kv_input(
            &state.provider_header_value,
            "provider-header-value",
            shared_word("gui.settings.providers.header_value_ph", "Value"),
            true,
        )
        .on_edit(|s: &mut State| &mut s.provider_header_value)
        .on_submit(|s: &mut State, _| s.commit_provider_header_form());
        header_body = header_body.child(
            row()
                .key("provider-header-form")
                .w_full()
                .center_y()
                .flex_wrap()
                .gap(7.0)
                .child(name_input)
                .child(value_input)
                .child(act_st_button(
                    "provider-header-save",
                    &shared_word("gui.add", "Add"),
                    StButtonStyle::Normal,
                    false,
                    !state.provider_busy,
                    State::commit_provider_header_form,
                ))
                .child(act_st_button(
                    "provider-header-cancel",
                    &shared_word("gui.cancel", "Cancel"),
                    StButtonStyle::Ghost,
                    false,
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
            false,
            !state.provider_busy,
            |s: &mut State| {
                s.provider_hdr_add = true;
                s.provider_ovl_add = false;
                s.provider_ovl_menu_open = false;
                s.provider_error = None;
            },
        )));
    }
    section = section.child(provider_sec_tight(
        "gui.settings.providers.headers",
        "Custom request headers",
        None,
        header_body,
    ));
    let overlays = state.provider_overlays(slug);
    let mut overlay_body = col().w_full().gap(0.0);
    if !overlays.is_empty() {
        let mut list = kv_list();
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
                .min_w(110.0)
                .h(32.0)
                .px(9.0)
                .center_y()
                .gap(6.0)
                .radius(CTL_R)
                .fill(color(SET_PAPER))
                .border_sides([1.0; 4], color(SET_RULE))
                .child(
                    plain(selected, 14.0, 450.0, SET_INK)
                        .font(TextStyle::new(14.0, 450.0).mono().lh(20.0))
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(glyph(&icons::CHEVRON_DOWN, 11.0, SET_FAINT))
                .on_press(|s: &mut State| {
                    s.provider_ovl_menu_open = !s.provider_ovl_menu_open;
                })
        } else {
            kv_input(
                &state.provider_overlay_model,
                "provider-overlay-model",
                shared_word("gui.settings.providers.model_id", "Model ID"),
                false,
            )
            .on_edit(|s: &mut State| &mut s.provider_overlay_model)
        };
        let label_input = kv_input(
            &state.provider_overlay_label,
            "provider-overlay-label",
            shared_word("gui.settings.providers.label_ph", "Shown as"),
            false,
        )
        .on_edit(|s: &mut State| &mut s.provider_overlay_label);
        let description_input = kv_input(
            &state.provider_overlay_description,
            "provider-overlay-description",
            shared_word(
                "gui.settings.providers.description_ph",
                "Description (optional)",
            ),
            false,
        )
        .on_edit(|s: &mut State| &mut s.provider_overlay_description);
        let effort_input = kv_input(
            &state.provider_overlay_efforts,
            "provider-overlay-efforts",
            shared_word(
                "gui.settings.providers.effort_ph",
                "Effort levels (comma-separated)",
            ),
            false,
        )
        .on_edit(|s: &mut State| &mut s.provider_overlay_efforts);
        overlay_body = overlay_body.child(
            row()
                .key("provider-overlay-form")
                .w_full()
                .center_y()
                .flex_wrap()
                .gap(7.0)
                .child(model_field)
                .child(label_input)
                .child(description_input)
                .child(effort_input)
                .child(act_st_button(
                    "provider-overlay-save",
                    &shared_word("gui.add", "Add"),
                    StButtonStyle::Normal,
                    false,
                    !state.provider_busy,
                    State::commit_provider_overlay_form,
                ))
                .child(act_st_button(
                    "provider-overlay-cancel",
                    &shared_word("gui.cancel", "Cancel"),
                    StButtonStyle::Ghost,
                    false,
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
            false,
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
    section = section.child(provider_sec_tight(
        "gui.settings.providers.display_names",
        "Model display names",
        None,
        overlay_body,
    ));
    section
}

pub(super) fn provider_detail(state: &State, provider: &ProviderModels) -> El {
    let kind = provider_kind(provider);
    let mut main = col()
        .key(format!("provider-detail-{}", provider.slug))
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .h_full()
        .pt(17.0)
        .pl(20.0)
        .pr(20.0)
        .pb(20.0)
        .gap(0.0)
        .scroll(ScrollSpec::default())
        .scroll_bar_styled(overlay_bar())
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
                .mt(24.0)
                .border_sides([1.0, 0.0, 0.0, 0.0], color(SET_RULE_SOFT))
                .child(act_st_button(
                    "provider-disconnect",
                    &shared_word(disconnect_key.0, disconnect_key.1),
                    StButtonStyle::Danger,
                    false,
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
                .px(15.0)
                .pb(9.0)
                .child(
                    text(error.to_owned())
                        .font(TextStyle::new(13.0, 400.0).lh(18.0))
                        .color(color(CLAY))
                        .wrap_anywhere(),
                ),
        );
    }
    main
}

pub(super) fn providers_page(state: &State, width: f32) -> El {
    let narrow = width <= SETTINGS_COMPACT;
    let page_width = if narrow {
        (width * 0.96 - 40.0).max(240.0)
    } else {
        ((width * 0.92).min(1240.0) - 236.0 - 40.0).max(240.0)
    };
    let side_width = if narrow {
        page_width
    } else {
        (page_width * 0.36).min(310.0)
    };
    let mut panel = col()
        .key("settings-providers-page")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .pt(18.0)
        .pl(20.0)
        .pr(20.0)
        .pb(26.0)
        .gap(0.0);
    if let Some(error) = &state.error {
        panel = panel.child(
            row()
                .key("provider-page-error")
                .role("alert")
                .px(15.0)
                .pb(9.0)
                .child(label(error, 13.0, 400.0, CLAY).wrap_anywhere()),
        );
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
                SET_INK,
            ))
            .child(label(message, 14.0, 400.0, SET_MUTED));
    };
    let current = current_chat_provider(state);
    let rows = provider_rows(&options.providers, &state.prov_q.text, state.prov_filt);
    let search_placeholder = shared_word("gui.model.prov_search_ph", "Search providers...");
    let search = text_input(&state.prov_q, TextStyle::new(14.0, 450.0).lh(20.0))
        .key("provider-search")
        .label(search_placeholder.clone())
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .px(11.0)
        .radius(CTL_R)
        .fill(color(SET_PAPER))
        .border_sides([1.0; 4], color(SET_CONTROL))
        .color(color(SET_INK))
        .placeholder(search_placeholder, color(SET_FAINT))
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
        .size(32.0, 32.0)
        .center()
        .radius(CTL_R)
        .fill(color(SET_PAPER))
        .border_sides([1.0; 4], color(SET_CONTROL))
        .hover_border(color(SET_ACCENT))
        .child(
            el().hover_alone()
                .child(glyph(&icons::FILTER, 15.0, SET_MUTED)),
        )
        .on_press(|s: &mut State| s.prov_filt_open = !s.prov_filt_open);
    let side_bg = color(SET_TP_SIDE);
    let mut side = col()
        .key("provider-side")
        .min_h(0.0)
        .padding(13.0)
        .gap(9.0)
        .fill(side_bg);
    if narrow {
        side = side
            .w_full()
            .h(200.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], color(SET_RULE));
    } else {
        side = side
            .w(side_width)
            .h_full()
            .border_sides([0.0, 1.0, 0.0, 0.0], color(SET_RULE));
    }
    let side = side.child(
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
            .px(12.0)
            .py(28.0)
            .center()
            .gap(8.0)
            .child(glyph(&icons::SEARCH, 18.0, FAINT))
            .child(shared_plain(
                "gui.model.prov_no_match",
                "No provider matches that.",
                13.0,
                400.0,
                FAINT,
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
            .px(24.0)
            .py(34.0)
            .center()
            .gap(8.0)
            .child(glyph(&icons::LIST_VIEW, 18.0, FAINT))
            .child(shared_plain(
                "gui.settings.providers.pick_one",
                "Choose a provider on the left",
                13.0,
                400.0,
                FAINT,
            )),
    };
    let mut frame = if narrow {
        col().child(side).child(detail)
    } else {
        row().child(side).child(detail)
    };
    frame = frame
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .radius(12.0)
        .fill(color(SET_PAPER_2))
        .border_sides([1.0; 4], color(SET_RULE))
        .clip_rounded(12.0);
    panel.child(frame)
}

fn sheet_tick(state: &str) -> El {
    let (fill, border, ink, glyph) = match state {
        "on" => (color(GOLD), color(FOCUS_WARM), INK_ON_AMBER, "\u{2713}"),
        "mixed" => (color(GOLD), color(FOCUS_WARM), INK_ON_AMBER, "\u{2013}"),
        _ => (Color::TRANSPARENT, color(RULE), FAINT, ""),
    };
    el().size(15.0, 15.0)
        .center()
        .radius(4.0)
        .fill(fill)
        .border_sides([1.5; 4], border)
        .child(plain(glyph, 10.0, 600.0, ink))
}

pub(super) fn provider_sheet(state: &State, provider: &ProviderModels, width: f32) -> El {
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
    let sheet_width = 470.0_f32.min((width - 32.0).max(240.0));
    let mut sheet = col()
        .key("provider-sheet")
        .role("dialog")
        .label(title)
        .w(sheet_width)
        .gap(0.0)
        .radius(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&floating(light_mode()))
        .transition(appear());
    let search = text_input(
        &state.provider_candidates_q,
        TextStyle::new(14.0, 450.0).lh(20.0),
    )
    .key("provider-sheet-search")
    .label(search_ph.clone())
    .grow(1.0)
    .min_w(0.0)
    .h(20.0)
    .px(0.0)
    .color(color(TEXT))
    .placeholder(search_ph, color(FAINT))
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
            .gap(9.0)
            .px(13.0)
            .py(9.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
            .child(glyph(&icons::SEARCH, 14.0, FAINT))
            .child(search),
    );
    if counts.len() > 2 {
        let mut tabs = row().w_full().gap(5.0).px(10.0).pt(8.0).pb(6.0).flex_wrap();
        for (kind_id, count) in &counts {
            let selected = kind == kind_id;
            let label_text = if kind_id == "all" {
                shared_word("gui.model.kind_all", "All")
            } else {
                shared_word(model_type_key(kind_id), model_type_fallback(kind_id))
            };
            let mut tab = row()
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
                    color(PANEL)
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
                .hover_fill(color(PANEL));
            if kind_id != "all"
                && let Some(icon) = kind_glyph(kind_id)
            {
                tab = tab.child(glyph(icon, 12.0, if selected { TEXT } else { MUTED }));
            }
            tab = tab
                .child(plain(
                    label_text,
                    13.0,
                    400.0,
                    if selected { TEXT } else { MUTED },
                ))
                .child(
                    text(count.to_string())
                        .font(TextStyle::new(11.0, 400.0).mono().lh(14.0))
                        .color(color(FAINT)),
                );
            let kind_owned = kind_id.clone();
            tabs = tabs
                .child(tab.on_press(move |s: &mut State| s.set_provider_sheet_kind(&kind_owned)));
        }
        sheet = sheet.child(
            col()
                .w_full()
                .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
                .child(tabs),
        );
    }
    let mut body = col()
        .key("provider-sheet-body")
        .w_full()
        .max_h(300.0)
        .scroll(ScrollSpec::default())
        .padding(6.0)
        .gap(0.0);
    if state.provider_candidates_loading {
        body = body.child(
            row()
                .key("provider-sheet-waiting")
                .w_full()
                .center()
                .gap(9.0)
                .px(14.0)
                .py(18.0)
                .child(spinner(13.0, FAINT))
                .child(shared_fill_plain(
                    "gui.settings.providers.fetching",
                    "Fetching the model list from {name}",
                    &[("name", &provider.name)],
                    13.0,
                    400.0,
                    FAINT,
                )),
        );
    }
    if state.provider_candidates_failed {
        body = body.child(
            col()
                .key("provider-sheet-note")
                .w_full()
                .mx(2.0)
                .mt(2.0)
                .mb(4.0)
                .px(9.0)
                .py(7.0)
                .radius(7.0)
                .fill(color(PANEL))
                .child(shared_plain(
                    "gui.settings.providers.no_list",
                    "This vendor has no model list endpoint; type a model ID",
                    12.0,
                    400.0,
                    MUTED,
                )),
        );
    }
    if !state.provider_candidates_loading {
        for (group_name, group_rows) in sheet_groups(&shown_rows, provider) {
            if !group_name.is_empty() {
                let filled: Vec<String> = group_rows
                    .iter()
                    .map(|candidate| candidate.id.clone())
                    .filter(|id| picked.contains(id))
                    .collect();
                let all_on = filled.len() == group_rows.len() && !group_rows.is_empty();
                let mixed = !filled.is_empty() && !all_on;
                let ids: Vec<String> = group_rows
                    .iter()
                    .map(|candidate| candidate.id.clone())
                    .collect();
                let group_label = shared_fill(
                    "gui.settings.providers.pick_group",
                    "Select all of {name}",
                    &[("name", &group_name)],
                );
                let tick_state = if all_on {
                    "on"
                } else if mixed {
                    "mixed"
                } else {
                    "off"
                };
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
                        .child(sheet_tick(tick_state))
                        .child(plain(group_name.clone(), 11.0, 600.0, MUTED).grow(1.0))
                        .child(
                            text(group_rows.len().to_string())
                                .font(TextStyle::new(10.0, 400.0).mono().lh(13.0))
                                .color(color(FAINT)),
                        )
                        .on_press(move |s: &mut State| {
                            s.set_provider_picked(&ids, !all_on);
                        }),
                );
            }
            for candidate in group_rows {
                let has = picked.contains(&candidate.id);
                let name = sheet_row_name(&candidate, &group_name, provider);
                let model_id = candidate.id.clone();
                let tick_state = if has { "on" } else { "off" };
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
                    .px(if group_name.is_empty() { 8.0 } else { 32.0 })
                    .py(6.0)
                    .radius(7.0)
                    .hover_fill(color(PANEL))
                    .child(sheet_tick(tick_state))
                    .child(
                        plain(name, 13.0, 450.0, TEXT)
                            .font(TextStyle::new(13.0, 450.0).mono().lh(18.0))
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    );
                if let Some(tags) = candidate_model_tags(&candidate) {
                    row_el = row_el.child(tags);
                }
                body = body.child(row_el.on_press(move |s: &mut State| {
                    s.toggle_provider_candidate(&model_id);
                }));
            }
        }
        if !query.is_empty() && !exact {
            if !shown_rows.is_empty() {
                body = body.child(
                    el().key("provider-sheet-divider")
                        .w_full()
                        .h(1.0)
                        .mx(4.0)
                        .my(6.0)
                        .fill(color(LINE_SOFT)),
                );
            }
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
            let mut chip = row()
                .key("provider-sheet-typed-kind")
                .role("button")
                .label(type_label)
                .focusable(true)
                .center_y()
                .gap(4.0)
                .px(7.0)
                .py(1.0)
                .radius(6.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .hover_border(color(GOLD));
            if let Some(icon) = typed_kind.as_deref().and_then(kind_glyph) {
                chip = chip.child(glyph(icon, 11.0, MUTED).key("provider-sheet-typed-kind-glyph"));
            }
            chip = chip
                .child(plain(kind_label, 11.0, 400.0, MUTED))
                .on_press(|s: &mut State| s.cycle_provider_sheet_typed_kind());
            body = body.child(
                row()
                    .key("provider-sheet-add-typed")
                    .role("button")
                    .label(format!("{add_id_label} {model}"))
                    .focusable(true)
                    .w_full()
                    .center_y()
                    .gap(9.0)
                    .px(8.0)
                    .py(6.0)
                    .radius(7.0)
                    .hover_fill(color(PANEL))
                    .child(
                        el().size(15.0, 15.0)
                            .center()
                            .radius(4.0)
                            .border_sides([1.0; 4], color(GOLD))
                            .child(plain("+", 10.0, 600.0, GOLD)),
                    )
                    .child(
                        plain(model, 13.0, 450.0, GOLD)
                            .font(TextStyle::new(13.0, 450.0).mono().lh(18.0))
                            .grow(1.0)
                            .min_w(0.0)
                            .truncate(),
                    )
                    .child(chip)
                    .child(plain(add_id_label, 11.5, 400.0, GOLD))
                    .on_press(|s: &mut State| s.add_typed_provider_model()),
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
                    .px(14.0)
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
        .gap(10.0)
        .pl(13.0)
        .pr(9.0)
        .py(7.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    if !shown_rows.is_empty() {
        let ids: Vec<String> = shown_rows
            .iter()
            .map(|candidate| candidate.id.clone())
            .collect();
        let shown_on = ids.iter().filter(|id| picked.contains(id)).count();
        let all_on = shown_on == shown_rows.len();
        let mixed = shown_on > 0 && !all_on;
        let tick_state = if all_on {
            "on"
        } else if mixed {
            "mixed"
        } else {
            "off"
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
                .gap(9.0)
                .pr(6.0)
                .py(4.0)
                .radius(6.0)
                .child(sheet_tick(tick_state))
                .child(plain(all_label, 13.0, 400.0, MUTED))
                .child(
                    text(shown_rows.len().to_string())
                        .font(TextStyle::new(13.0, 400.0).mono().lh(18.0))
                        .color(color(MUTED)),
                )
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
        let enabled = !picked.is_empty() && !state.provider_busy;
        let mut add = row()
            .key("provider-sheet-add")
            .role("button")
            .label(add_label.clone())
            .focusable(enabled)
            .disabled(!enabled)
            .h(28.0)
            .px(12.0)
            .min_w(if crate::i18n::is_chinese() {
                68.0
            } else {
                96.0
            })
            .center()
            .radius(7.0)
            .fill(color(TEXT))
            .border_sides([1.0; 4], color(TEXT))
            .hover_brightness(1.18)
            .press_scale(0.97)
            .child(plain(add_label, 12.5, 400.0, INK));
        if enabled {
            add = add.on_press(State::add_sheet_picked_models);
        } else {
            add = add.opacity(0.4);
        }
        foot = foot.child(add);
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
        .box_shadow(shadow(1.0, 2.0, 0.0, Color::BLACK.alpha(0.06)))
        .box_shadow(shadow(10.0, 24.0, -12.0, Color::BLACK.alpha(0.20)))
        .box_shadow(shadow(24.0, 56.0, -22.0, Color::BLACK.alpha(0.30)));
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
                .h(32.0)
                .px(9.0)
                .center_y()
                .radius(7.0)
                .fill(if is_on {
                    color(RAISED)
                } else {
                    Color::TRANSPARENT
                })
                .hover_fill(color(PANEL))
                .child(
                    plain(model.clone(), 13.0, if is_on { 600.0 } else { 400.0 }, TEXT)
                        .font(TextStyle::new(13.0, if is_on { 600.0 } else { 400.0 }).mono())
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
mod model_tags_tests {
    use super::{context_label, kind_glyph, model_tags};

    #[test]
    fn context_windows_round_like_the_web_client() {
        assert_eq!(context_label(512), "512");
        assert_eq!(context_label(128_000), "128K");
        assert_eq!(context_label(1_000_000), "1M");
        assert_eq!(context_label(1_500_000), "1.5M");
        assert_eq!(context_label(12_000_000), "12M");
        assert_eq!(context_label(128_500), "129K");
    }

    #[test]
    fn kind_glyphs_follow_the_react_table() {
        assert_eq!(kind_glyph("text").map(|icon| icon.name), Some("mtag-text"));
        assert_eq!(
            kind_glyph("image").map(|icon| icon.name),
            Some("mtag-image-generation")
        );
        assert_eq!(
            kind_glyph("audio").map(|icon| icon.name),
            Some("mtag-audio-generation")
        );
        assert_eq!(
            kind_glyph("video").map(|icon| icon.name),
            Some("mtag-video-generation")
        );
        assert_eq!(
            kind_glyph("embedding").map(|icon| icon.name),
            Some("mtag-embedding")
        );
        assert_eq!(
            kind_glyph("reranker").map(|icon| icon.name),
            Some("mtag-rerank")
        );
        assert!(kind_glyph("unknown").is_none());
    }

    #[test]
    fn model_tags_are_drawn_only_when_the_registry_publishes_a_fact() {
        assert!(model_tags("tags".into(), &[], &[], &[], None).is_none());
        assert!(model_tags("tags".into(), &["unknown".into()], &[], &[], None).is_none());
        assert!(
            model_tags(
                "tags".into(),
                &["embedding".into(), "reasoning".into()],
                &["text".into()],
                &["text".into()],
                Some(128_000),
            )
            .is_some()
        );
    }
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

fn act_st_button(
    key: &str,
    title: &str,
    style: StButtonStyle,
    small: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let (height, px, size, radius) = if small {
        (27.0, 10.0, 12.5, 7.0)
    } else {
        (32.0, 13.0, 13.0, 8.0)
    };
    let (bg, hover, border, hover_border, ink, weight) = match style {
        StButtonStyle::Normal => (INK, SET_PAPER_2, SET_CONTROL, SET_ACCENT, SET_INK, 400.0),
        StButtonStyle::Primary => (GO, GO, GO, GO, GO_INK, 500.0),
        StButtonStyle::Ghost => (PAPER, SET_PAPER_2, SET_RULE, SET_ACCENT, SET_MUTED, 400.0),
        StButtonStyle::Danger => (PAPER, SET_PAPER_2, CLAY, SET_ACCENT, CLAY, 400.0),
    };
    let mut control = row()
        .key(key)
        .role("button")
        .label(title.to_owned())
        .focusable(enabled)
        .disabled(!enabled)
        .h(height)
        .px(px)
        .gap(6.0)
        .center()
        .radius(radius)
        .fill(
            if style == StButtonStyle::Ghost || style == StButtonStyle::Danger {
                Color::TRANSPARENT
            } else {
                color(bg)
            },
        )
        .hover_fill(color(hover))
        .hover_border(color(hover_border))
        .press_scale(0.97)
        .border_sides([1.0; 4], color(border));
    if !small {
        control = control.min_w(if crate::i18n::is_chinese() {
            64.0
        } else {
            88.0
        });
    }
    if style == StButtonStyle::Primary {
        control = control.hover_brightness(1.18);
    }
    control = control.child(plain(title, size, weight, ink));
    if enabled {
        control.on_press(action)
    } else {
        control.opacity(0.4)
    }
}
