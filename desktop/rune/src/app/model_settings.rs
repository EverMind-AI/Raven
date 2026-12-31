//! Model provider and role settings state, split out of the main app module
//! to keep its source size in check while the settings pages mirror React.

use super::*;

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum ProvFilter {
    #[default]
    All,
    On,
    Direct,
    Gateway,
    OAuth,
    Local,
}

impl ProvFilter {
    pub const ALL: [ProvFilter; 6] = [
        ProvFilter::All,
        ProvFilter::On,
        ProvFilter::Direct,
        ProvFilter::Gateway,
        ProvFilter::OAuth,
        ProvFilter::Local,
    ];

    pub fn id(self) -> &'static str {
        match self {
            ProvFilter::All => "all",
            ProvFilter::On => "on",
            ProvFilter::Direct => "direct",
            ProvFilter::Gateway => "gateway",
            ProvFilter::OAuth => "oauth",
            ProvFilter::Local => "local",
        }
    }

    pub fn key(self) -> &'static str {
        match self {
            ProvFilter::All => "gui.model.prov_filter.all",
            ProvFilter::On => "gui.settings.providers.connected",
            ProvFilter::Direct => "gui.settings.providers.filter_direct",
            ProvFilter::Gateway => "gui.settings.providers.filter_gateway",
            ProvFilter::OAuth => "gui.settings.providers.filter_oauth",
            ProvFilter::Local => "gui.model.kind.local",
        }
    }

    pub fn fallback(self) -> &'static str {
        match self {
            ProvFilter::All => "All providers",
            ProvFilter::On => "Connected",
            ProvFilter::Direct => "Direct vendors",
            ProvFilter::Gateway => "Aggregators",
            ProvFilter::OAuth => "Browser sign-in",
            ProvFilter::Local => "Local deployment",
        }
    }
}

pub fn provider_kind(provider: &ProviderModels) -> &'static str {
    if provider.auth_type == "oauth" {
        "oauth"
    } else if provider.auth_type == "local" || provider.auth_type == "endpoint" {
        "local"
    } else {
        "key"
    }
}

pub fn provider_needs_key(provider: &ProviderModels) -> bool {
    provider_kind(provider) == "key"
}

pub fn provider_takes_key(provider: &ProviderModels) -> bool {
    provider_kind(provider) != "oauth" && provider.accepts_api_key
}

pub fn provider_takes_base(provider: &ProviderModels) -> bool {
    provider_kind(provider) == "local" || provider.needs_api_base
}

pub fn provider_group(provider: &ProviderModels) -> ProvFilter {
    if provider.gateway {
        ProvFilter::Gateway
    } else if provider.auth_type == "oauth" {
        ProvFilter::OAuth
    } else if provider.auth_type == "local" {
        ProvFilter::Local
    } else {
        ProvFilter::Direct
    }
}

pub fn provider_matches(provider: &ProviderModels, query: &str, filter: ProvFilter) -> bool {
    let needle = query.trim().to_lowercase();
    if !needle.is_empty()
        && !format!("{} {}", provider.name, provider.slug)
            .to_lowercase()
            .contains(&needle)
    {
        return false;
    }
    match filter {
        ProvFilter::All => true,
        ProvFilter::On => provider.authenticated,
        _ => provider_group(provider) == filter,
    }
}

pub fn provider_rows<'a>(
    providers: &'a [ProviderModels],
    query: &str,
    filter: ProvFilter,
) -> Vec<&'a ProviderModels> {
    let kept: Vec<&ProviderModels> = providers
        .iter()
        .filter(|provider| provider_matches(provider, query, filter))
        .collect();
    let mut rows: Vec<&ProviderModels> = kept
        .iter()
        .copied()
        .filter(|provider| provider.authenticated)
        .collect();
    rows.extend(kept.into_iter().filter(|provider| !provider.authenticated));
    rows
}

fn provider_raw_section<'a>(state: &'a State, slug: &str) -> Option<&'a Map<String, Value>> {
    state
        .settings_raw
        .get("providers")
        .and_then(Value::as_object)
        .and_then(|providers| providers.get(slug))
        .and_then(Value::as_object)
}

pub fn provider_config_text(state: &State, slug: &str, camel: &str, snake: &str) -> String {
    provider_raw_section(state, slug)
        .map(|section| obj_text(section, camel, snake))
        .unwrap_or_default()
}

pub fn provider_connection_base(state: &State, provider: &ProviderModels) -> String {
    let configured = provider_config_text(state, &provider.slug, "apiBase", "api_base");
    if !configured.is_empty() {
        return configured;
    }
    if let Some(base) = provider.api_base.as_deref().filter(|base| !base.is_empty()) {
        return base.to_owned();
    }
    provider.default_api_base.clone().unwrap_or_default()
}

pub fn provider_seed_base(state: &State, provider: &ProviderModels) -> String {
    let base_place = provider_kind(provider) != "oauth"
        && ((!provider_needs_key(provider) && provider_takes_base(provider))
            || !provider_takes_key(provider));
    if base_place {
        provider_connection_base(state, provider)
    } else {
        provider.api_base.clone().unwrap_or_default()
    }
}

pub fn current_chat_provider(state: &State) -> String {
    let configured = config_text(&state.settings_raw, "agents.defaults.provider");
    if !configured.is_empty() && configured != "auto" {
        return configured;
    }
    if let Some(options) = &state.models
        && !options.provider.is_empty()
    {
        return options.provider.clone();
    }
    state
        .models
        .as_ref()
        .and_then(|options| {
            options
                .providers
                .iter()
                .find(|provider| provider.is_current)
                .map(|provider| provider.slug.clone())
        })
        .unwrap_or_default()
}

pub fn role_display_name(role: &str) -> String {
    let key = format!("gui.settings.roles.{role}");
    crate::i18n::shared(&key).unwrap_or_else(|| role_name(role).to_owned())
}

pub fn roles_using(state: &State, slug: &str, model: Option<&str>) -> Vec<&'static str> {
    let chat = role_value(state, "chat");
    ROLE_IDS
        .iter()
        .copied()
        .filter(|role| {
            let own = role_value(state, role);
            let value = own.or_else(|| {
                role_follows_chat(state, role)
                    .then(|| chat.clone())
                    .flatten()
            });
            value.is_some_and(|value| {
                value.provider == slug && model.is_none_or(|model| value.model == model)
            })
        })
        .collect()
}

pub fn provider_key_is_ascii(key: &str) -> bool {
    key.chars().all(|ch| ('\x20'..='\x7e').contains(&ch))
}

pub fn format_token_count(value: u64) -> String {
    let digits = value.to_string();
    let mut out = String::new();
    for (index, ch) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

pub fn guess_model_kind(id: &str) -> &'static str {
    let bare = id.rsplit('/').next().unwrap_or(id).to_lowercase();
    if bare.contains("rerank") {
        return "reranker";
    }
    if bare.contains("embed") {
        return "embedding";
    }
    for prefix in ["bge", "gte", "e5", "m3e", "text2vec", "uae", "jina-clip"] {
        let mut rest = bare.as_str();
        while let Some(index) = rest.find(prefix) {
            let before = rest[..index].chars().next_back();
            let after = rest[index + prefix.len()..].chars().next();
            let start_ok = before.is_none_or(|ch| matches!(ch, '-' | '_' | '/'));
            let end_ok = after.is_none_or(|ch| matches!(ch, '-' | '_' | '.' | '/'));
            if start_ok && end_ok {
                return "embedding";
            }
            rest = &rest[index + prefix.len()..];
        }
    }
    "text"
}

pub fn model_own_id(provider: &ProviderModels, id: &str) -> String {
    let lower = id.to_lowercase();
    let heads: Vec<&str> = if !provider.route_names.is_empty() {
        provider.route_names.iter().map(String::as_str).collect()
    } else {
        vec![provider.slug.as_str()]
    };
    for head in heads {
        let prefix = format!("{}/", head.to_lowercase());
        if lower.starts_with(&prefix) && id.len() >= head.len() + 1 {
            return id[head.len() + 1..].to_owned();
        }
    }
    id.to_owned()
}

pub fn model_bare_id(provider: &ProviderModels, id: &str) -> String {
    model_own_id(provider, id).to_lowercase()
}

pub fn model_same(provider: &ProviderModels, left: &str, right: &str) -> bool {
    model_bare_id(provider, left) == model_bare_id(provider, right)
}

pub fn model_type_key(kind: &str) -> &'static str {
    match kind {
        "image" => "gui.model.type.image",
        "audio" => "gui.model.type.audio",
        "video" => "gui.model.type.video",
        "embedding" => "gui.model.type.embedding",
        "reranker" => "gui.model.type.reranker",
        _ => "gui.model.type.text",
    }
}

pub fn model_type_fallback(kind: &str) -> &'static str {
    match kind {
        "image" => "Image",
        "audio" => "Audio",
        "video" => "Video",
        "embedding" => "Embedding",
        "reranker" => "Reranker",
        _ => "Text",
    }
}

pub fn model_kind_of(provider: &ProviderModels, model: &str) -> String {
    model_kind(provider, model).to_owned()
}

pub fn sheet_all_rows(
    provider: &ProviderModels,
    candidates: &[ModelCandidate],
) -> Vec<ModelCandidate> {
    let seen: Vec<String> = candidates
        .iter()
        .map(|candidate| model_bare_id(provider, &candidate.id))
        .collect();
    let mut rows = candidates.to_vec();
    for model in &provider.configured_models {
        let bare = model_bare_id(provider, model);
        if seen.iter().any(|id| id == &bare) {
            continue;
        }
        rows.push(ModelCandidate {
            id: model.clone(),
            label: model.clone(),
            kind: model_kind(provider, model).to_owned(),
            added: true,
            source: String::new(),
            description: None,
            ..Default::default()
        });
    }
    rows
}

fn sheet_is_added(provider: &ProviderModels, candidate: &ModelCandidate) -> bool {
    candidate.added
        || provider.configured_models.iter().any(|configured| {
            model_bare_id(provider, configured) == model_bare_id(provider, &candidate.id)
        })
}

fn sheet_matches(candidate: &ModelCandidate, query: &str) -> bool {
    !query.is_empty()
        && (candidate.id.to_lowercase().contains(query)
            || candidate.label.to_lowercase().contains(query))
}

pub fn sheet_unadded_rows(
    provider: &ProviderModels,
    candidates: &[ModelCandidate],
) -> Vec<ModelCandidate> {
    sheet_all_rows(provider, candidates)
        .into_iter()
        .filter(|candidate| !sheet_is_added(provider, candidate))
        .collect()
}

pub fn sheet_shown_rows(
    provider: &ProviderModels,
    candidates: &[ModelCandidate],
    query: &str,
    kind: &str,
) -> Vec<ModelCandidate> {
    let needle = query.trim().to_lowercase();
    sheet_unadded_rows(provider, candidates)
        .into_iter()
        .filter(|candidate| needle.is_empty() || sheet_matches(candidate, &needle))
        .filter(|candidate| kind == "all" || candidate.kind == kind)
        .collect()
}

pub fn sheet_picked_effective(
    provider: &ProviderModels,
    candidates: &[ModelCandidate],
    picked: &[String],
) -> Vec<String> {
    let addable = sheet_unadded_rows(provider, candidates);
    picked
        .iter()
        .filter(|id| addable.iter().any(|candidate| &candidate.id == *id))
        .cloned()
        .collect()
}

pub fn sheet_kind_counts(
    provider: &ProviderModels,
    candidates: &[ModelCandidate],
    query: &str,
) -> Vec<(String, u64)> {
    let needle = query.trim().to_lowercase();
    let matched: Vec<ModelCandidate> = sheet_unadded_rows(provider, candidates)
        .into_iter()
        .filter(|candidate| needle.is_empty() || sheet_matches(candidate, &needle))
        .collect();
    let mut counts = vec![("all".to_owned(), matched.len() as u64)];
    for kind in ["text", "image", "embedding", "reranker", "audio", "video"] {
        let count = matched
            .iter()
            .filter(|candidate| candidate.kind == kind)
            .count() as u64;
        if count > 0 {
            counts.push((kind.to_owned(), count));
        }
    }
    counts
}

pub fn sheet_groups(
    rows: &[ModelCandidate],
    provider: &ProviderModels,
) -> Vec<(String, Vec<ModelCandidate>)> {
    let mut groups: Vec<(String, Vec<ModelCandidate>)> = Vec::new();
    for row in rows {
        let own = model_own_id(provider, &row.id);
        let group = own
            .split_once('/')
            .map(|(head, _)| head.to_owned())
            .unwrap_or_default();
        if let Some((_, entries)) = groups.iter_mut().find(|(name, _)| name == &group) {
            entries.push(row.clone());
        } else {
            groups.push((group, vec![row.clone()]));
        }
    }
    if groups.len() == 1 && groups[0].0.is_empty() {
        return groups;
    }
    groups.sort_by(
        |left, right| match (left.0.is_empty(), right.0.is_empty()) {
            (true, false) => std::cmp::Ordering::Greater,
            (false, true) => std::cmp::Ordering::Less,
            _ => left.0.cmp(&right.0),
        },
    );
    groups
}

pub fn sheet_row_name(
    candidate: &ModelCandidate,
    group: &str,
    provider: &ProviderModels,
) -> String {
    let text = if !candidate.label.is_empty() && candidate.label != candidate.id {
        candidate.label.clone()
    } else {
        model_own_id(provider, &candidate.id)
    };
    let prefix = format!("{group}/");
    if !group.is_empty() && text.starts_with(&prefix) {
        text[prefix.len()..].to_owned()
    } else {
        text
    }
}

impl State {
    pub fn show_models(&mut self) {
        self.settings_tab = SettingsTab::Model;
        self.reload_roles();
    }

    pub fn reload_roles(&mut self) {
        if !self.roles_busy && self.connection == Connection::Online {
            self.roles_busy = self.dispatch(Action::LoadRoles);
        }
    }

    pub fn open_role_picker(&mut self, role: &str) {
        if self.roles_busy {
            return;
        }
        self.role_picker = Some(role.to_owned());
        self.role_search = TextEdit::new("");
        self.model_picker_unfolded.clear();
        self.roles_status = None;
        if self.models.is_none() && !self.model_busy {
            self.model_busy = self.dispatch(Action::LoadModels);
        }
    }

    pub fn close_role_picker(&mut self) {
        self.role_picker = None;
    }

    pub fn pick_role(&mut self, model: &str, provider: &str, typed: bool) {
        let Some(role) = self.role_picker.clone() else {
            return;
        };
        if self.roles_busy || model.trim().is_empty() || provider.is_empty() {
            return;
        }
        let model = model.trim().to_owned();
        let kind = role_kind(&role).to_owned();
        let media_value = role_media_kind(&role)
            .map(|kind| media_selection(&self.settings_raw, kind, &model, Some(provider)));
        let disabled_tools = role_tool(&role).map(|tool| {
            let mut tools = disabled_tools(&self.settings_raw);
            tools.retain(|entry| entry != tool);
            tools
        });
        self.role_picker = None;
        self.roles_status = None;
        self.roles_busy = self.dispatch(Action::SetRole {
            role,
            model,
            provider: provider.to_owned(),
            kind,
            typed,
            media_value,
            disabled_tools,
        });
    }

    pub fn clear_role(&mut self, role: &str) {
        if self.roles_busy || !role_clearable(self, role) {
            return;
        }
        let media_value =
            role_media_kind(role).map(|kind| media_selection(&self.settings_raw, kind, "", None));
        let disabled_tools = role_tool(role).map(|tool| {
            let mut tools = disabled_tools(&self.settings_raw);
            if !tools.iter().any(|entry| entry == tool) {
                tools.push(tool.to_owned());
            }
            tools
        });
        self.roles_status = None;
        self.roles_busy = self.dispatch(Action::ClearRole {
            role: role.to_owned(),
            media_value,
            disabled_tools,
        });
    }

    pub fn connect_role_provider(&mut self, role: &str) {
        if self.onboard_open {
            self.onboard_add_provider(role);
            return;
        }
        self.role_picker = None;
        self.show_providers();
        if role_media_kind(role).is_some()
            && self
                .models
                .as_ref()
                .is_some_and(|options| options.providers.iter().any(|p| p.slug == "openrouter"))
        {
            self.select_provider("openrouter");
        }
    }

    pub fn toggle_chat_params(&mut self) {
        self.chat_params_open = !self.chat_params_open;
        if self.chat_params_open {
            if let Some(pin) = chat_context_pin(self) {
                self.role_context_input = TextEdit::new(&pin.to_string());
                self.chat_ctx_pending = false;
            }
        } else {
            self.chat_ctx_pending = false;
        }
    }

    pub fn set_chat_effort(&mut self, effort: Option<&str>) {
        if self.roles_busy {
            return;
        }
        let value = match effort {
            Some(effort) => json!(effort),
            None => Value::Null,
        };
        let message = match effort {
            Some(effort) => {
                crate::i18n::fill("Reasoning effort set to {effort}.", &[("effort", effort)])
            }
            None => crate::i18n::localize("Reasoning effort reset to the provider default.".into()),
        };
        self.roles_status = None;
        self.roles_busy = self.dispatch(Action::SetChatSetting {
            key: "agents.defaults.reasoningEffort".into(),
            value,
            message,
        });
    }

    pub fn bump_chat_iterations(&mut self, delta: i64) {
        if self.roles_busy {
            return;
        }
        let (unbounded, current) = chat_iter_cap(self);
        if unbounded {
            return;
        }
        let step = if current >= 100 { 10 } else { 1 };
        let next = current as i64 + delta * step;
        if next < 1 {
            self.roles_status = Some(crate::i18n::shared_fill(
                "gui.settings.roles.min",
                &[("n", "1")],
            ));
            return;
        }
        if next > 200 {
            self.roles_status = Some(crate::i18n::shared_fill(
                "gui.settings.roles.max",
                &[("n", "200")],
            ));
            return;
        }
        self.roles_status = None;
        self.roles_busy = self.dispatch(Action::SetChatSetting {
            key: "agents.defaults.maxToolIterations".into(),
            value: json!(next),
            message: crate::i18n::fill(
                "Tool iteration cap set to {next}.",
                &[("next", &next.to_string())],
            ),
        });
    }

    pub fn model_window(&self) -> Option<u64> {
        let provider = current_chat_provider(self);
        let options = self.models.as_ref()?;
        let model = {
            let configured = config_text(&self.settings_raw, "agents.defaults.model");
            if configured.is_empty() {
                options.model.clone()
            } else {
                configured
            }
        };
        options
            .providers
            .iter()
            .find(|entry| {
                entry.slug == provider || (provider.is_empty() && entry.slug == options.provider)
            })
            .and_then(|entry| entry.model_labels.get(&model))
            .and_then(|facts| facts.context_window)
            .filter(|window| *window > 0)
    }

    pub fn pick_chat_context_mode(&mut self, mode: &str) {
        if self.roles_busy {
            return;
        }
        let pin = chat_context_pin(self);
        if mode == "auto" {
            self.chat_ctx_pending = false;
            if pin.is_some() {
                self.roles_status = None;
                self.roles_busy = self.dispatch(Action::SetChatSetting {
                    key: "agents.defaults.contextWindowTokens".into(),
                    value: Value::Null,
                    message: "Context window follows the model again.".into(),
                });
            }
            return;
        }
        if pin.is_some() {
            return;
        }
        if let Some(window) = self.model_window() {
            self.chat_ctx_pending = false;
            self.roles_status = None;
            self.roles_busy = self.dispatch(Action::SetChatSetting {
                key: "agents.defaults.contextWindowTokens".into(),
                value: json!(window),
                message: crate::i18n::fill(
                    "Context window fixed at {value} tokens.",
                    &[("value", &format_token_count(window))],
                ),
            });
            return;
        }
        self.chat_ctx_pending = true;
        self.role_context_input = TextEdit::new("");
    }

    pub fn pin_chat_context(&mut self) {
        if self.roles_busy {
            return;
        }
        let text = self.role_context_input.text.trim().to_owned();
        let digits: String = text.chars().filter(|ch| ch.is_ascii_digit()).collect();
        let parsed = digits.parse::<u64>().ok().filter(|value| *value > 0);
        let Some(value) = parsed else {
            self.roles_status = Some(crate::i18n::shared_fill(
                "gui.settings.roles.ctx_min",
                &[("n", "1024")],
            ));
            return;
        };
        if value < 1024 {
            self.roles_status = Some(crate::i18n::shared_fill(
                "gui.settings.roles.ctx_min",
                &[("n", "1024")],
            ));
            return;
        }
        if chat_context_pin(self) == Some(value) {
            self.chat_ctx_pending = false;
            return;
        }
        self.roles_status = None;
        self.roles_busy = self.dispatch(Action::SetChatSetting {
            key: "agents.defaults.contextWindowTokens".into(),
            value: json!(value),
            message: crate::i18n::fill(
                "Context window fixed at {value} tokens.",
                &[("value", &format_token_count(value))],
            ),
        });
    }

    pub fn clear_chat_context_pin(&mut self) {
        self.pick_chat_context_mode("auto");
    }

    pub fn show_providers(&mut self) {
        let previous = self.provider.clone();
        self.settings_tab = SettingsTab::Providers;
        self.prov_q = TextEdit::new("");
        self.prov_filt = ProvFilter::All;
        self.prov_filt_open = false;
        self.provider_error = None;
        self.provider_status = None;
        self.provider_adv_open = None;
        self.provider_hdr_add = false;
        self.provider_ovl_add = false;
        self.provider_ovl_menu_open = false;
        self.provider_models_all = None;
        self.provider_candidates_for = None;
        self.provider_candidates_loading = false;
        self.provider_candidates_failed = false;
        let current = current_chat_provider(self);
        let provider_known = |slug: &str| {
            self.models
                .as_ref()
                .is_some_and(|options| options.providers.iter().any(|p| p.slug == slug))
        };
        if !current.is_empty() && provider_known(&current) {
            self.select_provider(&current);
        } else if let Some(previous) = previous.filter(|slug| provider_known(slug)) {
            self.select_provider(&previous);
        } else {
            self.provider = None;
        }
        if self.settings_raw.is_empty() && !self.about_busy {
            self.about_busy = self.dispatch(Action::LoadSettingsInfo);
        }
    }

    pub fn select_provider(&mut self, slug: &str) {
        if self.provider.as_deref() == Some(slug) {
            self.provider_error = None;
            return;
        }
        self.provider = Some(slug.to_owned());
        self.provider_error = None;
        self.provider_status = None;
        self.provider_key = TextEdit::new("").secure();
        // The key on screen belongs to the provider the reader just left.
        self.provider_key_shown = None;
        self.provider_revealed = String::new();
        self.provider_visible = false;
        self.provider_model = TextEdit::new("");
        self.provider_header_name = TextEdit::new("");
        self.provider_header_value = TextEdit::new("").secure();
        self.provider_protocol_model = TextEdit::new("");
        self.provider_overlay_model = TextEdit::new("");
        self.provider_overlay_label = TextEdit::new("");
        self.provider_overlay_description = TextEdit::new("");
        self.provider_overlay_efforts = TextEdit::new("");
        self.provider_hdr_add = false;
        self.provider_ovl_add = false;
        self.provider_ovl_menu_open = false;
        self.provider_oauth = None;
        let provider = self.models.as_ref().and_then(|options| {
            options
                .providers
                .iter()
                .find(|entry| entry.slug == slug)
                .cloned()
        });
        let base = provider
            .as_ref()
            .map(|provider| provider_seed_base(self, provider))
            .unwrap_or_default();
        let deploy = provider_config_text(self, slug, "deployment", "deployment");
        let version = provider_config_text(self, slug, "apiVersion", "api_version");
        self.provider_base = TextEdit::new(&base);
        self.provider_deploy = TextEdit::new(&deploy);
        self.provider_version = TextEdit::new(&version);
    }

    fn provider_refuse(&mut self, message: String) {
        self.provider_error = Some(message);
        self.provider_busy = false;
    }

    pub fn selected_provider(&self) -> Option<ProviderModels> {
        let slug = self.provider.as_deref()?;
        self.models.as_ref().and_then(|options| {
            options
                .providers
                .iter()
                .find(|provider| provider.slug == slug)
                .cloned()
        })
    }

    pub fn save_key(&mut self) {
        self.save_key_with_fields(Map::new());
    }

    pub fn save_key_with_fields(&mut self, fields: Map<String, Value>) {
        let Some(provider) = self.selected_provider() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let slug = provider.slug.clone();
        let kind = provider_kind(&provider);
        let needs_key = provider_needs_key(&provider);
        let takes_key = provider_takes_key(&provider);
        let takes_base = provider_takes_base(&provider);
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
        let key = if self.provider_key.text == self.provider_revealed {
            String::new()
        } else {
            self.provider_key.text.trim().to_owned()
        };
        let base = self.provider_base.text.trim().to_owned();
        if !key.is_empty() && !provider_key_is_ascii(&key) {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.key_not_ascii").unwrap_or_default(),
            );
            return;
        }
        if (needs_key || endpoint_key) && key.is_empty() && !provider.authenticated {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.key_first").unwrap_or_default(),
            );
            return;
        }
        if takes_base && base.is_empty() {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.base_first").unwrap_or_default(),
            );
            return;
        }
        let shown_base = provider_connection_base(self, &provider);
        let base_changed = base_place.is_some() && !base.is_empty() && base != shown_base.trim();
        if key.is_empty()
            && (endpoint_key || (needs_key && !(base_place.is_some() && !base.is_empty())))
        {
            if endpoint_key && base_changed {
                let mut fields = Map::new();
                fields.insert("api_base".into(), json!(base));
                self.provider_busy = self.dispatch(Action::SetProviderFields { slug, fields });
                return;
            }
            let button =
                crate::i18n::shared("gui.settings.update").unwrap_or_else(|| "Update".to_owned());
            self.provider_refuse(crate::i18n::shared_fill(
                "gui.settings.providers.key_unchanged",
                &[("button", &button)],
            ));
            return;
        }
        let base_param = if base_place.is_some() && !base.is_empty() {
            base
        } else {
            String::new()
        };
        self.provider_error = None;
        let vendor = provider.name.clone();
        self.provider_busy = self.dispatch(Action::SaveKey {
            slug,
            vendor,
            key,
            base: base_param,
            fields,
        });
    }

    pub fn recheck_provider(&mut self, slug: &str) {
        if self.provider_probe_busy.as_deref() == Some(slug) {
            return;
        }
        self.provider_probe_busy = Some(slug.to_owned());
        if !self.dispatch(Action::ProbeProvider {
            slug: slug.to_owned(),
        }) {
            self.provider_probe_busy = None;
        }
    }

    pub fn toggle_provider_key_visibility(&mut self) {
        let Some(provider) = self.selected_provider() else {
            return;
        };
        if self.provider_visible {
            if !self.provider_revealed.is_empty()
                && self.provider_key.text == self.provider_revealed
            {
                self.provider_key = TextEdit::new("").secure();
            }
            self.provider_revealed.clear();
            self.provider_key_shown = None;
            self.provider_visible = false;
            self.provider_key.set_revealed(false);
            return;
        }
        if !self.provider_key.text.is_empty() || !provider.authenticated || self.provider_busy {
            self.provider_visible = true;
            self.provider_key.set_revealed(true);
            return;
        }
        self.provider_key_shown = None;
        let slug = provider.slug.clone();
        if self.dispatch(Action::RevealProviderKey { slug }) {
            self.provider_busy = true;
        } else {
            self.provider_visible = true;
            self.provider_key.set_revealed(true);
        }
    }

    pub fn set_provider_fields(&mut self, fields: Map<String, Value>) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::SetProviderFields { slug, fields });
    }

    pub fn commit_provider_base_field(&mut self) {
        let Some(provider) = self.selected_provider() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let base = self.provider_base.text.trim().to_owned();
        let current = provider.api_base.clone().unwrap_or_default();
        if base == current.trim() {
            return;
        }
        let mut fields = Map::new();
        fields.insert("api_base".into(), json!(base));
        self.set_provider_fields(fields);
    }

    pub fn reset_provider_advanced_base(&mut self) {
        let Some(_provider) = self.selected_provider() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_base = TextEdit::new("");
        let mut fields = Map::new();
        fields.insert("api_base".into(), json!(""));
        self.set_provider_fields(fields);
    }

    pub fn commit_provider_deployment(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let value = self.provider_deploy.text.trim().to_owned();
        let current = provider_config_text(self, &slug, "deployment", "deployment");
        if value.is_empty() || value == current {
            return;
        }
        let mut fields = Map::new();
        fields.insert("deployment".into(), json!(value));
        self.set_provider_fields(fields);
    }

    pub fn commit_provider_version(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let value = self.provider_version.text.trim().to_owned();
        let current = provider_config_text(self, &slug, "apiVersion", "api_version");
        if value.is_empty() || value == current {
            return;
        }
        let mut fields = Map::new();
        fields.insert("api_version".into(), json!(value));
        self.set_provider_fields(fields);
    }

    pub fn open_provider_sheet(&mut self, slug: &str) {
        if self.provider_candidates_for.as_deref() == Some(slug) {
            self.provider_candidates_for = None;
            return;
        }
        self.provider_candidates_for = Some(slug.to_owned());
        self.provider_candidates_q = TextEdit::new("");
        self.provider_candidates_kind = "all".into();
        self.provider_candidates_typed = None;
        self.provider_picked.clear();
        self.provider_candidates_loading = true;
        self.provider_candidates_failed = false;
        let sent = self.dispatch(Action::FetchProviderModels {
            slug: slug.to_owned(),
        });
        if sent {
            self.provider_busy = true;
        } else {
            // The preview scene answers for itself from its bundled list.
            self.provider_candidates_loading = false;
        }
    }

    pub fn close_provider_sheet(&mut self) {
        self.provider_candidates_for = None;
        self.provider_candidates_loading = false;
        self.provider_candidates_failed = false;
        self.provider_candidates_typed = None;
    }

    pub fn set_provider_sheet_kind(&mut self, kind: &str) {
        self.provider_candidates_kind = kind.to_owned();
    }

    pub fn cycle_provider_sheet_typed_kind(&mut self) {
        let query = self.provider_candidates_q.text.trim().to_owned();
        let current = self
            .provider_candidates_typed
            .clone()
            .or_else(|| {
                let guessed = guess_model_kind(&query);
                (guessed != "text").then(|| guessed.to_owned())
            })
            .unwrap_or_else(|| "auto".to_owned());
        let next = match current.as_str() {
            "auto" => "text",
            "text" => "image",
            "image" => "embedding",
            "embedding" => "reranker",
            "reranker" => "audio",
            "audio" => "video",
            _ => "text",
        };
        self.provider_candidates_typed = Some(next.to_owned());
    }

    pub fn add_typed_provider_model(&mut self) {
        let Some(slug) = self.provider_candidates_for.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let model = self.provider_candidates_q.text.trim().to_owned();
        if model.is_empty() {
            return;
        }
        let kind = self.provider_candidates_typed.clone();
        self.provider_busy = self.dispatch(Action::AddProviderModelKind { slug, model, kind });
    }

    pub fn add_sheet_picked_models(&mut self) {
        let Some(slug) = self.provider_candidates_for.clone() else {
            return;
        };
        let Some(provider) = self.selected_provider() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let models =
            sheet_picked_effective(&provider, &self.provider_candidates, &self.provider_picked);
        if models.is_empty() {
            return;
        }
        self.provider_busy = self.dispatch(Action::AddProviderModels { slug, models });
    }

    pub fn commit_provider_header_form(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let extra_headers = self
            .selected_provider()
            .map(|provider| provider.extra_headers)
            .unwrap_or_default();
        let name = self.provider_header_name.text.trim().to_owned();
        let value = self.provider_header_value.text.trim().to_owned();
        if name.is_empty() {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.header_name_first").unwrap_or_default(),
            );
            return;
        }
        if value.is_empty() {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.header_value_first")
                    .unwrap_or_default(),
            );
            return;
        }
        if extra_headers
            .keys()
            .any(|existing| existing.eq_ignore_ascii_case(&name))
        {
            self.provider_refuse(crate::i18n::shared_fill(
                "gui.settings.providers.header_exists",
                &[("name", &name)],
            ));
            return;
        }
        self.provider_hdr_add = false;
        self.provider_header_name = TextEdit::new("");
        self.provider_header_value = TextEdit::new("").secure();
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::SetProviderHeader {
            slug,
            name,
            value: Some(value),
        });
    }

    pub fn commit_provider_overlay_form(&mut self) {
        let Some(provider) = self.selected_provider() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let model = self.provider_overlay_model.text.trim().to_owned();
        let label = self.provider_overlay_label.text.trim().to_owned();
        let description = self.provider_overlay_description.text.trim().to_owned();
        let reasoning_efforts: Vec<String> = self
            .provider_overlay_efforts
            .text
            .split(',')
            .map(str::trim)
            .filter(|word| !word.is_empty())
            .map(str::to_owned)
            .collect();
        if model.is_empty() {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.model_first").unwrap_or_default(),
            );
            return;
        }
        if label.is_empty() {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.label_first").unwrap_or_default(),
            );
            return;
        }
        self.provider_ovl_add = false;
        self.provider_ovl_menu_open = false;
        self.provider_busy = self.dispatch(Action::SetProviderOverlay {
            slug: provider.slug,
            model,
            label,
            description,
            reasoning_efforts,
            clear: false,
        });
    }

    pub fn remove_provider_header(&mut self, name: &str) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::SetProviderHeader {
            slug,
            name: name.to_owned(),
            value: None,
        });
    }

    pub fn remove_provider_overlay_label(&mut self, model: &str) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_error = None;
        let model = model.to_owned();
        self.provider_busy = self.dispatch(Action::SetProviderOverlay {
            slug,
            model,
            label: String::new(),
            description: String::new(),
            reasoning_efforts: Vec::new(),
            clear: true,
        });
    }

    pub fn check_key(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_status = Some("Checking key...".into());
        self.provider_busy = self.dispatch(Action::CheckKey {
            slug,
            key: self.provider_key.text.trim().to_owned(),
            base: self.provider_base.text.trim().to_owned(),
        });
    }

    /// Read back the key one provider saved. The gateway keeps it in the
    /// provider's own section, so it is asked for on a press rather than
    /// carried along on every read of the provider list.
    pub fn reveal_provider_key(&mut self, slug: &str) {
        if self.provider_busy {
            return;
        }
        self.provider_key_shown = None;
        self.provider_status = Some("Reading the saved key...".into());
        self.provider_busy = self.dispatch(Action::RevealProviderKey {
            slug: slug.to_owned(),
        });
    }

    /// Put the key away again.
    pub fn hide_provider_key(&mut self) {
        if self.provider_visible {
            self.toggle_provider_key_visibility();
        }
        self.provider_key_shown = None;
    }

    pub fn disconnect_provider(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let used = roles_using(self, &slug, None);
        if !used.is_empty() {
            let roles: Vec<String> = used.iter().map(|role| role_display_name(role)).collect();
            self.provider_refuse(crate::i18n::shared_fill(
                "gui.settings.providers.in_use",
                &[("roles", &roles.join(", "))],
            ));
            return;
        }
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::Disconnect { slug });
    }

    pub fn add_provider_model(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let model = self.provider_model.text.trim().to_owned();
        if model.is_empty() {
            self.provider_refuse("Enter a model id to add.".into());
            return;
        }
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::AddProviderModel { slug, model });
    }

    /// Ask the provider what it serves right now. The answer is the vendor's
    /// own list; a vendor that does not answer still leaves the bundled
    /// catalogue to read.
    pub fn fetch_provider_models(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_busy = self.dispatch(Action::FetchProviderModels { slug });
    }

    /// Pick or unpick one model the vendor named.
    pub fn toggle_provider_candidate(&mut self, model: &str) {
        if let Some(index) = self
            .provider_picked
            .iter()
            .position(|picked| picked == model)
        {
            self.provider_picked.remove(index);
        } else {
            self.provider_picked.push(model.to_owned());
        }
    }

    pub fn set_provider_picked(&mut self, models: &[String], on: bool) {
        for model in models {
            let at = self
                .provider_picked
                .iter()
                .position(|picked| picked == model);
            if on && at.is_none() {
                self.provider_picked.push(model.clone());
            } else if !on && let Some(index) = at {
                self.provider_picked.remove(index);
            }
        }
    }

    /// Put the picked models on the provider's own list, in one write.
    pub fn add_picked_provider_models(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let models = self.provider_picked.clone();
        if models.is_empty() {
            return;
        }
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::AddProviderModels { slug, models });
    }

    pub fn remove_provider_model(&mut self, model: &str) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let used = roles_using(self, &slug, Some(model));
        if !used.is_empty() {
            let roles: Vec<String> = used.iter().map(|role| role_display_name(role)).collect();
            self.provider_refuse(crate::i18n::shared_fill(
                "gui.settings.providers.model_in_use",
                &[("roles", &roles.join(", ")), ("model", model)],
            ));
            return;
        }
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::RemoveProviderModel {
            slug,
            model: model.to_owned(),
        });
    }

    pub fn reset_provider_base(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_error = None;
        self.provider_base = TextEdit::new("");
        self.provider_busy = self.dispatch(Action::SetProviderBase {
            slug,
            base: String::new(),
        });
    }

    pub fn add_provider_header(&mut self) {
        self.commit_provider_header_form();
    }

    pub fn set_provider_protocol(&mut self, protocol: &str) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let model = self.provider_protocol_model.text.trim().to_owned();
        if model.is_empty() {
            self.provider_status = Some("Enter a model id for the protocol.".into());
            return;
        }
        self.provider_status = Some("Saving protocol...".into());
        self.provider_busy = self.dispatch(Action::SetProviderProtocol {
            slug,
            model,
            protocol: protocol.to_owned(),
        });
    }

    pub fn start_provider_oauth(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_status = Some("Starting sign-in...".into());
        self.provider_busy = self.dispatch(Action::OauthLogin { slug });
    }

    pub fn open_provider_oauth_uri(&mut self, tx: &mut Tx) {
        let Some(uri) = self.provider_oauth.as_ref().map(|oauth| oauth.uri.clone()) else {
            return;
        };
        if let Err(error) = tx.open_url_then(&uri, |s: &mut State, result, _| {
            if let Err(error) = result {
                s.provider_status = Some(crate::i18n::fill(
                    "Could not open the sign-in page: {error}",
                    &[("error", &error.to_string())],
                ));
            }
        }) {
            self.provider_status = Some(crate::i18n::fill(
                "Could not open the sign-in page: {error}",
                &[("error", &error.to_string())],
            ));
        }
    }

    pub fn poll_provider_oauth(&mut self, seconds: f64) -> bool {
        let Some(oauth) = self.provider_oauth.clone() else {
            return false;
        };
        if oauth.expired {
            return false;
        }
        if seconds >= oauth.until {
            if let Some(current) = self.provider_oauth.as_mut() {
                current.expired = true;
            }
            if !self.model_busy {
                self.model_busy = self.dispatch(Action::LoadModels);
            }
            return false;
        }
        if !self.model_busy && seconds >= oauth.next_poll {
            if let Some(current) = self.provider_oauth.as_mut() {
                current.next_poll = seconds + 3.0;
            }
            self.model_busy = self.dispatch(Action::LoadModels);
        }
        true
    }

    pub fn add_provider_overlay(&mut self) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        let model = self.provider_overlay_model.text.trim().to_owned();
        let label = self.provider_overlay_label.text.trim().to_owned();
        let description = self.provider_overlay_description.text.trim().to_owned();
        let reasoning_efforts: Vec<String> = self
            .provider_overlay_efforts
            .text
            .split(',')
            .map(str::trim)
            .filter(|word| !word.is_empty())
            .map(str::to_owned)
            .collect();
        if model.is_empty() {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.model_first").unwrap_or_default(),
            );
            return;
        }
        if label.is_empty() {
            self.provider_refuse(
                crate::i18n::shared("gui.settings.providers.label_first").unwrap_or_default(),
            );
            return;
        }
        self.provider_error = None;
        self.provider_busy = self.dispatch(Action::SetProviderOverlay {
            slug,
            model,
            label,
            description,
            reasoning_efforts,
            clear: false,
        });
    }

    pub fn clear_provider_overlay(&mut self, model: &str) {
        let Some(slug) = self.provider.clone() else {
            return;
        };
        if self.provider_busy {
            return;
        }
        self.provider_status = Some("Clearing model display name...".into());
        self.provider_busy = self.dispatch(Action::SetProviderOverlay {
            slug,
            model: model.to_owned(),
            label: String::new(),
            description: String::new(),
            reasoning_efforts: Vec::new(),
            clear: true,
        });
    }

    pub fn provider_overlays(&self, slug: &str) -> Vec<ProviderOverlay> {
        let Some(section) = self
            .settings_raw
            .get("providers")
            .and_then(Value::as_object)
            .and_then(|providers| providers.get(slug))
            .and_then(Value::as_object)
        else {
            return Vec::new();
        };
        let Some(overlay) = section
            .get("modelOverlay")
            .or_else(|| section.get("model_overlay"))
            .and_then(Value::as_object)
        else {
            return Vec::new();
        };
        let mut rows: Vec<ProviderOverlay> = overlay
            .iter()
            .map(|(model, value)| {
                let field = |key: &str| {
                    value
                        .get(key)
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_owned()
                };
                let reasoning_efforts: Vec<String> = value
                    .get("reasoningEfforts")
                    .or_else(|| value.get("reasoning_efforts"))
                    .and_then(Value::as_array)
                    .map(|items| {
                        items
                            .iter()
                            .filter_map(Value::as_str)
                            .map(str::to_owned)
                            .collect()
                    })
                    .unwrap_or_default();
                ProviderOverlay {
                    model: model.clone(),
                    label: field("label"),
                    description: field("description"),
                    reasoning_efforts,
                }
            })
            .filter(|overlay| {
                !overlay.label.is_empty()
                    || !overlay.description.is_empty()
                    || !overlay.reasoning_efforts.is_empty()
            })
            .collect();
        rows.sort_by(|left, right| left.model.cmp(&right.model));
        rows
    }
}
