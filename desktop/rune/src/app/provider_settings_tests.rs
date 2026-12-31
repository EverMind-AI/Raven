//! Provider settings and role picker behavior.

use super::*;

fn provider(value: Value) -> ProviderModels {
    serde_json::from_value(value).expect("provider fixture")
}

fn fixture_state(providers: Vec<ProviderModels>, current_provider: &str, model: &str) -> State {
    let mut state = State::default();
    state.connection = Connection::Online;
    let (sender, receiver) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    // The receiver stays alive for the whole test so dispatched actions land.
    std::mem::forget(receiver);
    state.models = Some(ModelOptions {
        model: model.into(),
        provider: current_provider.into(),
        providers,
        oauth_completed_attempts: BTreeMap::new(),
    });
    state
}

fn channel(state: &mut State) -> tokio::sync::mpsc::UnboundedReceiver<Action> {
    let (sender, receiver) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    receiver
}

fn catalogue_rows() -> Vec<ProviderModels> {
    vec![
        provider(serde_json::json!({"slug": "anthropic", "name": "Anthropic", "auth_type": "key"})),
        provider(serde_json::json!({
            "slug": "openrouter", "name": "OpenRouter", "auth_type": "key",
            "gateway": true, "authenticated": true
        })),
        provider(serde_json::json!({
            "slug": "custom", "name": "Custom", "auth_type": "endpoint", "gateway": true
        })),
        provider(serde_json::json!({
            "slug": "azure_openai", "name": "Azure OpenAI", "auth_type": "endpoint",
            "needs_api_base": true
        })),
        provider(serde_json::json!({
            "slug": "minimax_global", "name": "MiniMax", "auth_type": "oauth",
            "accepts_api_key": false
        })),
        provider(serde_json::json!({
            "slug": "ollama", "name": "Ollama", "auth_type": "local", "needs_api_base": true
        })),
    ]
}

#[test]
fn the_catalogue_filters_every_vendor_into_one_shape_bucket() {
    let rows = catalogue_rows();
    let ids = |filter: ProvFilter, query: &str| -> Vec<String> {
        provider_rows(&rows, query, filter)
            .into_iter()
            .map(|provider| provider.slug.clone())
            .collect()
    };
    assert_eq!(ids(ProvFilter::Direct, ""), ["anthropic", "azure_openai"]);
    assert_eq!(ids(ProvFilter::Gateway, ""), ["openrouter", "custom"]);
    assert_eq!(ids(ProvFilter::OAuth, ""), ["minimax_global"]);
    assert_eq!(ids(ProvFilter::Local, ""), ["ollama"]);
    for row in &rows {
        let buckets: Vec<ProvFilter> = [
            ProvFilter::Direct,
            ProvFilter::Gateway,
            ProvFilter::OAuth,
            ProvFilter::Local,
        ]
        .into_iter()
        .filter(|filter| provider_matches(row, "", *filter))
        .collect();
        assert_eq!(buckets.len(), 1, "{} falls into one shape", row.slug);
    }
}

#[test]
fn connected_vendors_lead_the_catalogue_in_registry_order() {
    let rows = catalogue_rows();
    assert_eq!(
        provider_rows(&rows, "", ProvFilter::All)
            .into_iter()
            .map(|provider| provider.slug.as_str())
            .collect::<Vec<_>>(),
        [
            "openrouter",
            "anthropic",
            "custom",
            "azure_openai",
            "minimax_global",
            "ollama"
        ]
    );
    assert_eq!(
        provider_rows(&rows, "", ProvFilter::On)
            .into_iter()
            .map(|provider| provider.slug.as_str())
            .collect::<Vec<_>>(),
        ["openrouter"]
    );
    assert_eq!(
        provider_rows(&rows, "CUST", ProvFilter::Gateway)
            .into_iter()
            .map(|provider| provider.slug.as_str())
            .collect::<Vec<_>>(),
        ["custom"]
    );
    assert_eq!(
        provider_rows(&rows, "zure", ProvFilter::All)[0].slug,
        "azure_openai"
    );
    assert!(!provider_matches(&rows[0], "nothing", ProvFilter::All));
}

#[test]
fn provider_kind_helpers_follow_the_registry_shapes() {
    let rows = catalogue_rows();
    assert_eq!(provider_kind(&rows[0]), "key");
    assert!(provider_needs_key(&rows[0]));
    assert!(provider_takes_key(&rows[0]));
    assert!(!provider_takes_base(&rows[0]));
    assert_eq!(provider_kind(&rows[3]), "local");
    assert!(!provider_needs_key(&rows[3]));
    assert!(provider_takes_base(&rows[3]));
    assert_eq!(provider_kind(&rows[4]), "oauth");
    assert!(!provider_takes_key(&rows[4]));
    assert_eq!(provider_kind(&rows[5]), "local");
    assert!(provider_takes_base(&rows[5]));
}

#[test]
fn roles_using_counts_a_role_following_chat_through_chat_provider() {
    let mut state = fixture_state(
        vec![
            provider(
                serde_json::json!({"slug": "anthropic", "name": "Anthropic", "authenticated": true}),
            ),
            provider(
                serde_json::json!({"slug": "openrouter", "name": "OpenRouter", "authenticated": true}),
            ),
        ],
        "anthropic",
        "claude-opus-4-5",
    );
    state.everos_roles = Some(
        serde_json::from_value(serde_json::json!({
            "available": true,
            "sections": {"llm": {"model": "openai/gpt-4o", "provider": "openrouter"}}
        }))
        .unwrap(),
    );
    assert_eq!(roles_using(&state, "anthropic", None), ["chat", "title"]);
    assert_eq!(roles_using(&state, "openrouter", None), ["memllm"]);
    assert_eq!(
        roles_using(&state, "anthropic", Some("claude-opus-4-5")),
        ["chat", "title"]
    );
    assert!(roles_using(&state, "anthropic", Some("claude-sonnet-4-5")).is_empty());
    assert_eq!(
        roles_using(&state, "openrouter", Some("openai/gpt-4o")),
        ["memllm"]
    );
}

#[test]
fn disconnecting_a_provider_a_role_runs_on_is_refused() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "anthropic", "name": "Anthropic", "authenticated": true
        }))],
        "anthropic",
        "claude-sonnet-4-5",
    );
    state.provider = Some("anthropic".into());
    let mut receiver = channel(&mut state);
    state.disconnect_provider();
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.provider_error.as_deref(),
        Some(
            crate::i18n::shared_fill(
                "gui.settings.providers.in_use",
                &[(
                    "roles",
                    &format!(
                        "{}, {}",
                        role_display_name("chat"),
                        role_display_name("title")
                    )
                )]
            )
            .as_str()
        )
    );
    state.models.as_mut().unwrap().model.clear();
    state.models.as_mut().unwrap().provider.clear();
    state.provider_error = None;
    let mut receiver = channel(&mut state);
    state.disconnect_provider();
    assert!(state.provider_busy);
    assert!(matches!(
        receiver.try_recv(),
        Ok(Action::Disconnect { slug }) if slug == "anthropic"
    ));
}

#[test]
fn removing_a_model_a_role_uses_is_refused_and_another_is_removed() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "anthropic", "name": "Anthropic", "authenticated": true,
            "configured_models": ["claude-opus-4-5", "claude-sonnet-4-5"]
        }))],
        "anthropic",
        "claude-opus-4-5",
    );
    state.provider = Some("anthropic".into());
    let mut receiver = channel(&mut state);
    state.remove_provider_model("claude-opus-4-5");
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.provider_error.as_deref(),
        Some(
            crate::i18n::shared_fill(
                "gui.settings.providers.model_in_use",
                &[
                    (
                        "roles",
                        &format!(
                            "{}, {}",
                            role_display_name("chat"),
                            role_display_name("title")
                        )
                    ),
                    ("model", "claude-opus-4-5")
                ]
            )
            .as_str()
        )
    );
    state.provider_error = None;
    let mut receiver = channel(&mut state);
    state.remove_provider_model("claude-sonnet-4-5");
    assert!(state.provider_busy);
    assert!(matches!(
        receiver.try_recv(),
        Ok(Action::RemoveProviderModel { slug, model })
            if slug == "anthropic" && model == "claude-sonnet-4-5"
    ));
}

#[test]
fn saving_a_key_refuses_bad_and_unchanged_keys_before_any_write() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "openai", "name": "OpenAI", "auth_type": "key"
        }))],
        "",
        "",
    );
    state.provider = Some("openai".into());
    let mut receiver = channel(&mut state);
    state.provider_key = TextEdit::new("sk-\u{e9}").secure();
    state.save_key();
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.provider_error.as_deref(),
        crate::i18n::shared("gui.settings.providers.key_not_ascii").as_deref()
    );
    state.provider_key = TextEdit::new("").secure();
    state.save_key();
    assert_eq!(
        state.provider_error.as_deref(),
        crate::i18n::shared("gui.settings.providers.key_first").as_deref()
    );
    state.models.as_mut().unwrap().providers[0].authenticated = true;
    state.provider_key = TextEdit::new("").secure();
    state.provider_revealed.clear();
    state.save_key();
    assert_eq!(
        state.provider_error.as_deref(),
        Some(
            crate::i18n::shared_fill(
                "gui.settings.providers.key_unchanged",
                &[(
                    "button",
                    &crate::i18n::shared("gui.settings.update").unwrap_or_default()
                )]
            )
            .as_str()
        )
    );
    state.provider_error = None;
    let mut receiver = channel(&mut state);
    state.provider_key = TextEdit::new("sk-new").secure();
    state.save_key();
    assert!(state.provider_busy);
    match receiver.try_recv() {
        Ok(Action::SaveKey {
            slug,
            vendor,
            key,
            base,
            ..
        }) => {
            assert_eq!(
                (slug.as_str(), vendor.as_str(), key.as_str()),
                ("openai", "OpenAI", "sk-new")
            );
            assert!(base.is_empty());
        }
        _ => panic!("the new key is sent for checking and saving"),
    }
}

#[test]
fn an_unchanged_revealed_key_is_treated_as_no_new_key() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "openai", "name": "OpenAI", "authenticated": true
        }))],
        "",
        "",
    );
    state.provider = Some("openai".into());
    state.provider_revealed = "sk-saved".into();
    state.provider_key = TextEdit::new("sk-saved").secure();
    let mut receiver = channel(&mut state);
    state.save_key();
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.provider_error.as_deref(),
        Some(
            crate::i18n::shared_fill(
                "gui.settings.providers.key_unchanged",
                &[(
                    "button",
                    &crate::i18n::shared("gui.settings.update").unwrap_or_default()
                )]
            )
            .as_str()
        )
    );
}

#[test]
fn an_endpoint_address_edited_alone_goes_through_set_fields() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "custom", "name": "Custom", "authenticated": true,
            "auth_type": "endpoint", "accepts_api_key": true, "needs_api_base": true,
            "api_base": "https://relay.example/v1"
        }))],
        "",
        "",
    );
    state.provider = Some("custom".into());
    state.provider_base = TextEdit::new("https://relay2.example/v1");
    let mut receiver = channel(&mut state);
    state.save_key();
    assert!(state.provider_busy);
    match receiver.try_recv() {
        Ok(Action::SetProviderFields { slug, fields }) => {
            assert_eq!(slug, "custom");
            assert_eq!(
                fields.get("api_base"),
                Some(&serde_json::json!("https://relay2.example/v1"))
            );
        }
        _ => panic!("the address alone is patched through set_fields"),
    }
}

#[test]
fn a_local_provider_needs_its_address_before_connecting() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "ollama", "name": "Ollama", "auth_type": "local",
            "accepts_api_key": false, "needs_api_base": true
        }))],
        "",
        "",
    );
    state.provider = Some("ollama".into());
    state.provider_base = TextEdit::new("");
    let mut receiver = channel(&mut state);
    state.save_key();
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.provider_error.as_deref(),
        crate::i18n::shared("gui.settings.providers.base_first").as_deref()
    );
}

#[test]
fn a_header_needs_a_name_a_value_and_no_duplicate() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "openrouter", "name": "OpenRouter", "authenticated": true,
            "gateway": true, "extra_headers": {"X-Title": "Raven"}
        }))],
        "",
        "",
    );
    state.provider = Some("openrouter".into());
    state.provider_header_name = TextEdit::new("");
    state.provider_header_value = TextEdit::new("abc").secure();
    let mut receiver = channel(&mut state);
    state.commit_provider_header_form();
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.provider_error.as_deref(),
        crate::i18n::shared("gui.settings.providers.header_name_first").as_deref()
    );
    state.provider_header_name = TextEdit::new("x-title");
    state.commit_provider_header_form();
    assert_eq!(
        state.provider_error.as_deref(),
        Some(
            crate::i18n::shared_fill(
                "gui.settings.providers.header_exists",
                &[("name", "x-title")]
            )
            .as_str()
        )
    );
    state.provider_header_name = TextEdit::new("APP-Code");
    state.provider_header_value = TextEdit::new("").secure();
    state.commit_provider_header_form();
    assert_eq!(
        state.provider_error.as_deref(),
        crate::i18n::shared("gui.settings.providers.header_value_first").as_deref()
    );
    state.provider_error = None;
    state.provider_header_value = TextEdit::new("abc").secure();
    let mut receiver = channel(&mut state);
    state.commit_provider_header_form();
    assert!(!state.provider_hdr_add);
    assert!(matches!(
        receiver.try_recv(),
        Ok(Action::SetProviderHeader { slug, name, value })
            if slug == "openrouter" && name == "APP-Code" && value.as_deref() == Some("abc")
    ));
}

#[test]
fn an_overlay_needs_a_model_and_a_label() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "anthropic", "name": "Anthropic", "authenticated": true
        }))],
        "",
        "",
    );
    state.provider = Some("anthropic".into());
    let mut receiver = channel(&mut state);
    state.commit_provider_overlay_form();
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.provider_error.as_deref(),
        crate::i18n::shared("gui.settings.providers.model_first").as_deref()
    );
    state.provider_overlay_model = TextEdit::new("claude-sonnet-4-5");
    state.commit_provider_overlay_form();
    assert_eq!(
        state.provider_error.as_deref(),
        crate::i18n::shared("gui.settings.providers.label_first").as_deref()
    );
    state.provider_overlay_label = TextEdit::new("Sonnet 4.5");
    state.provider_overlay_description = TextEdit::new("fast");
    state.provider_overlay_efforts = TextEdit::new("low, high");
    state.provider_error = None;
    let mut receiver = channel(&mut state);
    state.commit_provider_overlay_form();
    assert!(matches!(
        receiver.try_recv(),
        Ok(Action::SetProviderOverlay { slug, model, label, description, reasoning_efforts, clear })
            if slug == "anthropic"
                && model == "claude-sonnet-4-5"
                && label == "Sonnet 4.5"
                && description == "fast"
                && reasoning_efforts == ["low", "high"]
                && !clear
    ));
}

#[test]
fn sheet_rows_strip_the_provider_prefix_and_group_by_vendor() {
    let provider = provider(serde_json::json!({
        "slug": "gw", "name": "Gateway",
        "configured_models": ["claude-opus-4-5"]
    }));
    assert_eq!(
        model_own_id(&provider, "gw/vendor/llama-4"),
        "vendor/llama-4"
    );
    assert_eq!(
        model_bare_id(&provider, "GW/Claude-Opus-4-5"),
        "claude-opus-4-5"
    );
    let candidates = vec![
        ModelCandidate {
            id: "gw/claude-opus-4-5".into(),
            label: "Opus".into(),
            kind: "text".into(),
            added: false,
            source: "live".into(),
            description: None,
            ..Default::default()
        },
        ModelCandidate {
            id: "gw/vendor/haiku".into(),
            label: "Haiku".into(),
            kind: "text".into(),
            added: false,
            source: "live".into(),
            description: None,
            ..Default::default()
        },
    ];
    let unadded = sheet_unadded_rows(&provider, &candidates);
    assert_eq!(unadded.len(), 1);
    assert_eq!(unadded[0].id, "gw/vendor/haiku");
    let groups = sheet_groups(&unadded, &provider);
    assert_eq!(groups.len(), 1);
    assert_eq!(groups[0].0, "vendor");
}

#[test]
fn sheet_rows_group_gateway_ids_by_vendor_and_name_them_without_the_group() {
    let provider = provider(serde_json::json!({
        "slug": "anthropic", "name": "Anthropic"
    }));
    let candidates = vec![
        ModelCandidate {
            id: "anthropic/zeta/one".into(),
            label: "Zeta One".into(),
            kind: "text".into(),
            added: false,
            source: "live".into(),
            description: None,
            ..Default::default()
        },
        ModelCandidate {
            id: "anthropic/alpha/two".into(),
            label: "Alpha Two".into(),
            kind: "text".into(),
            added: false,
            source: "live".into(),
            description: None,
            ..Default::default()
        },
        ModelCandidate {
            id: "bare-one".into(),
            label: "bare-one".into(),
            kind: "text".into(),
            added: false,
            source: "live".into(),
            description: None,
            ..Default::default()
        },
    ];
    let groups = sheet_groups(&sheet_unadded_rows(&provider, &candidates), &provider);
    let names: Vec<&str> = groups.iter().map(|(name, _)| name.as_str()).collect();
    assert_eq!(names, ["alpha", "zeta", ""]);
    let row = &groups[0].1[0];
    assert_eq!(sheet_row_name(row, "alpha", &provider), "Alpha Two");
    let counts = sheet_kind_counts(&provider, &candidates, "");
    assert_eq!(counts[0], ("all".into(), 3));
    assert_eq!(counts[1], ("text".into(), 3));
    assert_eq!(
        sheet_shown_rows(&provider, &candidates, "two", "all").len(),
        1
    );
}

#[test]
fn model_kind_guesses_follow_the_registry_names() {
    assert_eq!(guess_model_kind("my-team/bge-x"), "embedding");
    assert_eq!(guess_model_kind("text-embedding-3-small"), "embedding");
    assert_eq!(guess_model_kind("cohere-rerank-v3"), "reranker");
    assert_eq!(guess_model_kind("gpt-image-2"), "text");
    assert_eq!(model_type_key("embedding"), "gui.model.type.embedding");
    assert_eq!(model_type_fallback("reranker"), "Reranker");
}

#[test]
fn chat_limits_refuse_out_of_range_values_before_any_write() {
    let mut state = State::default();
    let (sender, mut receiver) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"maxToolIterations": 200}}
    }))
    .unwrap();
    state.bump_chat_iterations(1);
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.roles_status.as_deref(),
        Some(crate::i18n::shared_fill("gui.settings.roles.max", &[("n", "200")]).as_str())
    );
    state.roles_status = None;
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"maxToolIterations": 1}}
    }))
    .unwrap();
    state.bump_chat_iterations(-1);
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.roles_status.as_deref(),
        Some(crate::i18n::shared_fill("gui.settings.roles.min", &[("n", "1")]).as_str())
    );
    state.roles_status = None;
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"maxToolIterations": 0}}
    }))
    .unwrap();
    state.bump_chat_iterations(1);
    assert!(receiver.try_recv().is_err());
    assert_eq!(chat_iter_cap(&state), (true, 40));
}

#[test]
fn a_fixed_context_window_below_the_floor_is_refused() {
    let mut state = State::default();
    let (sender, mut receiver) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.role_context_input = TextEdit::new("512");
    state.pin_chat_context();
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        state.roles_status.as_deref(),
        Some(crate::i18n::shared_fill("gui.settings.roles.ctx_min", &[("n", "1024")]).as_str())
    );
    state.roles_status = None;
    state.role_context_input = TextEdit::new("50000");
    state.pin_chat_context();
    assert!(state.roles_busy);
    assert!(matches!(
        receiver.try_recv(),
        Ok(Action::SetChatSetting { key, value, .. })
            if key == "agents.defaults.contextWindowTokens" && value == serde_json::json!(50000)
    ));
}

#[test]
fn the_context_mode_takes_the_model_window_when_it_is_known() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "openrouter", "name": "OpenRouter", "authenticated": true,
            "model_labels": {"openai/gpt-4o": {"label": "GPT-4o", "context_window": 128000}}
        }))],
        "openrouter",
        "openai/gpt-4o",
    );
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"model": "openai/gpt-4o"}}
    }))
    .unwrap();
    state
        .settings_raw
        .insert("providers".into(), serde_json::json!({"openrouter": {}}));
    let mut receiver = channel(&mut state);
    state.pick_chat_context_mode("pin");
    assert!(state.roles_busy);
    assert!(matches!(
        receiver.try_recv(),
        Ok(Action::SetChatSetting { value, .. }) if value == serde_json::json!(128000)
    ));
    state.roles_busy = false;
    state.settings_raw.insert(
        "agents".into(),
        serde_json::json!({"defaults": {"model": "openai/gpt-4o", "contextWindowTokens": 300000}}),
    );
    let mut receiver = channel(&mut state);
    state.pick_chat_context_mode("auto");
    assert!(matches!(
        receiver.try_recv(),
        Ok(Action::SetChatSetting { value, .. }) if value.is_null()
    ));
}

#[test]
fn an_unknown_window_asks_for_a_number_instead_of_inventing_one() {
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "openrouter", "name": "OpenRouter", "authenticated": true
        }))],
        "openrouter",
        "openai/gpt-4o",
    );
    state.provider_busy = false;
    let mut receiver = channel(&mut state);
    state.pick_chat_context_mode("pin");
    assert!(receiver.try_recv().is_err());
    assert!(state.chat_ctx_pending);
    assert!(state.role_context_input.text.is_empty());
}

#[test]
fn the_context_pin_reads_the_servers_answer_once_settings_loaded() {
    let mut state = State::default();
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"contextWindowTokens": 300000}}
    }))
    .unwrap();
    assert_eq!(chat_context_pin(&state), Some(300000));
    state.context_window_loaded = true;
    state.context_window_tokens = None;
    assert_eq!(chat_context_pin(&state), None);
    state.context_window_tokens = Some(128000);
    assert_eq!(chat_context_pin(&state), Some(128000));
}

#[test]
fn token_counts_and_model_names_use_react_formatting() {
    assert_eq!(format_token_count(300000), "300,000");
    assert_eq!(format_token_count(1024), "1,024");
    assert_eq!(format_token_count(40), "40");
    let provider = provider(serde_json::json!({
        "slug": "openrouter", "name": "OpenRouter",
        "configured_models": ["openrouter/vendor/model-a"],
        "model_labels": {"openrouter/vendor/model-a": {"label": "Model A"}}
    }));
    assert_eq!(
        model_own_id(&provider, "openrouter/vendor/model-a"),
        "vendor/model-a"
    );
    assert!(model_same(
        &provider,
        "openrouter/vendor/model-a",
        "vendor/model-a"
    ));
}

#[test]
fn the_typed_model_kind_cycles_in_the_react_order() {
    let mut state = State::default();
    state.provider_candidates_q = TextEdit::new("zzz");
    let mut seen = Vec::new();
    for _ in 0..7 {
        state.cycle_provider_sheet_typed_kind();
        seen.push(state.provider_candidates_typed.clone().unwrap_or_default());
    }
    assert_eq!(
        seen,
        [
            "text",
            "image",
            "embedding",
            "reranker",
            "audio",
            "video",
            "text"
        ]
    );
    state.provider_candidates_q = TextEdit::new("text-embedding-3-small");
    state.provider_candidates_typed = None;
    state.cycle_provider_sheet_typed_kind();
    assert_eq!(state.provider_candidates_typed.as_deref(), Some("reranker"));
}

#[test]
fn a_failed_catalogue_load_marks_the_chip_and_retries() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.apply(Update::ModelLoadFailed, &mut Tx::default());
    assert!(state.model_failed);
    assert!(!state.model_busy);
    assert!(
        state
            .notices
            .iter()
            .any(|notice| notice.text == "Could not load the model list. Click the model to retry.")
    );
    let mut receiver = channel(&mut state);
    state.toggle_model_picker();
    assert!(!state.model_failed);
    assert!(!state.model_picker_open);
    assert!(matches!(receiver.try_recv(), Ok(Action::LoadModels)));
    state.model_busy = false;
    state.models = None;
    state.model_busy = true;
    state.toggle_model_picker();
    assert!(!state.model_picker_open);
    assert!(
        state
            .notices
            .iter()
            .any(|notice| notice.text == "The model list is still loading. Try again shortly.")
    );
}

#[test]
fn a_switched_model_is_announced_in_the_catalogue_s_words() {
    crate::i18n::set_language("en");
    let mut state = fixture_state(
        vec![provider(serde_json::json!({
            "slug": "acme", "name": "Acme", "authenticated": true
        }))],
        "acme",
        "acme/original",
    );
    let _receiver = channel(&mut state);
    state.apply(
        Update::ModelChosen {
            model: "acme/chat-one".into(),
            provider: "acme".into(),
        },
        &mut Tx::default(),
    );
    assert!(state.notices.is_empty());
    let notice = crate::i18n::shared_fill("gui.model.pick_switched", &[("name", "chat-one")]);
    state.apply(Update::Toast(notice), &mut Tx::default());
    assert_eq!(state.notices.len(), 1);
    assert!(
        state
            .notices
            .iter()
            .any(|notice| notice.text == "Switched to chat-one")
    );
}
