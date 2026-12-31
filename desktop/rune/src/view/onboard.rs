//! First-run model, web tools, agent connectors and data sync steps.

use super::*;
use crate::app::{ROLE_IDS, web_key_ready};

fn card(title: String) -> El {
    col()
        .w_full()
        .radius(12.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .padding(16.0)
        .gap(12.0)
        .child(label(title, 14.0, 600.0, TEXT))
}

fn provider_form(
    state: &State,
    p: &ProviderModels,
    off: &[&ProviderModels],
    cancel: bool,
    layer: &mut Vec<El>,
) -> El {
    let slug = p.slug.clone();
    let open = state.onboard_vendor_menu == Some("provider");
    let title = shared_word("gui.settings.providers.vendor", "Vendor");
    let trigger = row()
        .key("onboard-provider-menu")
        .role("button")
        .label(&title)
        .has_popup(HasPopup::Menu)
        .expanded(open)
        .focusable(!state.provider_busy)
        .disabled(state.provider_busy)
        .center_y()
        .gap(8.0)
        .h(32.0)
        .px(10.0)
        .radius(CTL_R)
        .border_sides([1.0; 4], color(RULE))
        .child(label(&p.name, 13.5, 500.0, TEXT))
        .child(glyph(&icons::CHEVRON_DOWN, 11.0, MUTED))
        .on_press(move |s: &mut State| s.onboard_vendor_menu = (!open).then_some("provider"));
    let mut menu = rune_kit::Menu::new("onboard-provider-menu")
        .label(title.clone())
        .trigger(trigger)
        .open(open)
        .on_close(|s: &mut State| s.onboard_vendor_menu = None);
    for choice in off {
        let id = choice.slug.clone();
        menu = menu.item(
            rune_kit::MenuItem::new(choice.name.clone())
                .key(format!("onboard-provider-{id}"))
                .checked(id == slug)
                .on_select(move |s: &mut State| {
                    s.onboard_vendor_menu = None;
                    s.onboard_select_provider(&id);
                }),
        );
    }
    let mut body = col().w_full().gap(10.0).child(
        row()
            .w_full()
            .center_y()
            .child(label(title, 13.0, 500.0, TEXT).grow(1.0))
            .child(menu.build(&raven_kit(light_mode()), layer)),
    );
    if p.auth_type == "oauth" {
        let id = slug.clone();
        let auth_label = shared_word("gui.settings.providers.auth", "Authorization");
        let subscription = shared_word("gui.settings.providers.subscription", "Subscription");
        body = body.child(
            col()
                .key("onboard-provider-oauth")
                .w_full()
                .gap(8.0)
                .child(label(auth_label.as_str(), 13.0, 500.0, TEXT))
                .child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(8.0)
                        .child(button(
                            "onboard-sign-in",
                            &shared_word("gui.settings.providers.auth_browser", "Sign in"),
                            false,
                            !state.provider_busy,
                            move |s: &mut State| {
                                s.provider = Some(id.clone());
                                s.start_provider_oauth();
                            },
                        ))
                        .child(
                            row()
                                .key("onboard-oauth-subscription")
                                .px(7.0)
                                .py(2.0)
                                .radius(6.0)
                                .fill(color(WASH))
                                .border_sides([1.0; 4], color(RULE))
                                .child(label(subscription.as_str(), 11.5, 500.0, MUTED)),
                        ),
                ),
        );
        if let Some(oauth) = state.provider_oauth.as_ref().filter(|v| v.slug == p.slug) {
            if oauth.expired {
                body = body.child(
                    label(
                        shared_word(
                            "gui.settings.providers.oauth_expired",
                            "The code expired before the sign-in finished. Start again.",
                        )
                        .as_str(),
                        13.0,
                        450.0,
                        ERROR,
                    )
                    .key("onboard-oauth-expired")
                    .wrap_anywhere(),
                );
            } else {
                let code = shared_fill(
                    "gui.settings.providers.oauth_code",
                    "Enter code {code} at",
                    &[("code", &oauth.code)],
                );
                body = body
                    .child(label(code.as_str(), 13.0, 500.0, TEXT).key("onboard-oauth-code"))
                    .child(
                        row()
                            .key("onboard-oauth-open")
                            .role("button")
                            .label(oauth.uri.as_str())
                            .focusable(true)
                            .child(label(&oauth.uri, 13.0, 500.0, GOLD).wrap_anywhere())
                            .on_press(State::open_provider_oauth_uri),
                    );
            }
        }
    } else {
        let local_kind = matches!(p.auth_type.as_str(), "local" | "endpoint");
        if p.accepts_api_key {
            let id = slug.clone();
            let key = shared_word("gui.settings.providers.api_key", "API key");
            let mut caption = row()
                .center_y()
                .gap(6.0)
                .child(label(&key, 13.0, 500.0, TEXT));
            if let Some(url) = p.key_url.clone() {
                let get_key = shared_word("gui.settings.get_key", "Get a key");
                caption = caption.child(
                    row()
                        .key("onboard-provider-help")
                        .role("button")
                        .help(get_key.clone())
                        .focusable(true)
                        .label(get_key.as_str())
                        .child(glyph(&icons::LINK_SQUARE, 14.0, MUTED))
                        .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(&url, tx)),
                );
            }
            let placeholder = if local_kind {
                shared_word(
                    "gui.settings.providers.key_optional_ph",
                    "API key, if the server wants one",
                )
            } else {
                shared_word("gui.settings.providers.paste_key", "API key")
            };
            body = body.child(caption).child(
                text_input(&state.provider_key, TextStyle::new(13.0, 450.0))
                    .key("provider-key")
                    .secure()
                    .label(key)
                    .w_full()
                    .h(34.0)
                    .px(9.0)
                    .color(color(TEXT))
                    .radius(CTL_R)
                    .fill(color(BASE))
                    .border_sides([1.0; 4], color(RULE))
                    .placeholder(placeholder, color(MUTED))
                    .disabled(state.provider_busy)
                    .on_edit(|s: &mut State| &mut s.provider_key)
                    .on_submit(move |s: &mut State, _| s.onboard_connect(&id)),
            );
        }
        if local_kind || p.needs_api_base {
            let title = shared_word("gui.settings.providers.base", "Service address");
            let placeholder = if local_kind {
                "http://localhost:11434".to_owned()
            } else if p.needs_api_base {
                "https://".to_owned()
            } else {
                p.default_api_base.clone().unwrap_or_else(|| {
                    shared_word("gui.settings.providers.base_default", "Default")
                })
            };
            body = body.child(label(&title, 13.0, 500.0, TEXT)).child(
                text_input(&state.provider_base, TextStyle::new(13.0, 450.0))
                    .key("provider-base")
                    .label(title)
                    .w_full()
                    .h(34.0)
                    .px(9.0)
                    .color(color(TEXT))
                    .radius(CTL_R)
                    .fill(color(BASE))
                    .border_sides([1.0; 4], color(RULE))
                    .placeholder(placeholder, color(MUTED))
                    .disabled(state.provider_busy)
                    .on_edit(|s: &mut State| &mut s.provider_base),
            );
        }
        if p.slug == "azure_openai" {
            let deploy_label = shared_word("gui.settings.providers.deployment", "Deployment");
            let version_label = shared_word("gui.settings.providers.api_version", "API version");
            body = body
                .child(label(deploy_label.as_str(), 13.0, 500.0, TEXT))
                .child(
                    text_input(&state.provider_deploy, TextStyle::new(13.0, 450.0))
                        .key("onboard-provider-deployment")
                        .label(deploy_label)
                        .w_full()
                        .h(34.0)
                        .px(9.0)
                        .color(color(TEXT))
                        .radius(CTL_R)
                        .fill(color(BASE))
                        .border_sides([1.0; 4], color(RULE))
                        .placeholder(
                            shared_word(
                                "gui.settings.providers.deployment_ph",
                                "Leave empty when it equals the model ID",
                            ),
                            color(MUTED),
                        )
                        .disabled(state.provider_busy)
                        .on_edit(|s: &mut State| &mut s.provider_deploy),
                )
                .child(label(version_label.as_str(), 13.0, 500.0, TEXT))
                .child(
                    text_input(&state.provider_version, TextStyle::new(13.0, 450.0))
                        .key("onboard-provider-api-version")
                        .label(version_label)
                        .w_full()
                        .h(34.0)
                        .px(9.0)
                        .color(color(TEXT))
                        .radius(CTL_R)
                        .fill(color(BASE))
                        .border_sides([1.0; 4], color(RULE))
                        .placeholder("2024-10-21", color(MUTED))
                        .disabled(state.provider_busy)
                        .on_edit(|s: &mut State| &mut s.provider_version),
                );
        }
    }
    let mut actions = row().w_full().justify_end().gap(8.0);
    if cancel {
        actions = actions.child(button(
            "onboard-cancel-provider",
            &shared_word("gui.cancel", "Cancel"),
            false,
            !state.provider_busy,
            |s: &mut State| {
                s.provider = None;
                s.provider_key = TextEdit::new("");
                s.provider_base = TextEdit::new("");
                s.provider_status = None;
                s.provider_error = None;
            },
        ));
    }
    if p.auth_type != "oauth" {
        actions = actions.child(button(
            "onboard-connect",
            &shared_word("gui.settings.providers.connect", "Connect"),
            true,
            !state.provider_busy,
            move |s: &mut State| s.onboard_connect(&slug),
        ));
    }
    if let Some(error) = state
        .provider_error
        .as_deref()
        .filter(|text| !text.is_empty())
    {
        actions = actions.child(
            label(error, 12.5, 500.0, CLAY)
                .key("onboard-provider-error")
                .role("alert")
                .wrap_anywhere(),
        );
    }
    body.child(actions)
}

fn model_step(state: &State, layer: &mut Vec<El>) -> El {
    let (on, off): (Vec<_>, Vec<_>) = state
        .models
        .iter()
        .flat_map(|options| options.providers.iter())
        .partition(|p| p.authenticated);
    let mut providers = card(shared_fill(
        "gui.settings.providers.title",
        "Providers ({n})",
        &[("n", &on.len().to_string())],
    ));
    let form = off
        .iter()
        .copied()
        .find(|p| Some(&p.slug) == state.provider.as_ref())
        .or_else(|| {
            if on.is_empty() {
                off.first().copied()
            } else {
                None
            }
        });
    if let Some(p) = form {
        providers = providers.child(provider_form(state, p, &off, !on.is_empty(), layer));
    } else if let Some(p) = off.first() {
        let slug = p.slug.clone();
        providers = providers.child(button(
            "onboard-add-provider",
            &shared_word("gui.settings.providers.add", "+ Add a provider"),
            false,
            !state.provider_busy,
            move |s: &mut State| s.select_provider(&slug),
        ));
    } else if on.is_empty() {
        providers = providers.child(label(
            shared_word("gui.settings.providers.none", "No provider connected yet"),
            13.0,
            450.0,
            MUTED,
        ));
    }
    if let Some(status) = &state.provider_status {
        providers = providers.child(label(status, 12.5, 450.0, MUTED).wrap_anywhere());
    }
    for p in on {
        let id = p.slug.clone();
        let probe = state.provider_probes.get(&id);
        let rejected = probe.is_some_and(|probe| probe.refused);
        let warned = probe.is_some_and(|probe| super::probe_tone(probe) == "warn");
        let chip = if rejected {
            shared_word("gui.settings.providers.key_rejected", "Key rejected")
        } else {
            shared_word("gui.settings.providers.connected", "Connected")
        };
        let chip_ink = if rejected {
            CLAY
        } else if warned {
            GOLD
        } else {
            GREEN
        };
        let mut line = row()
            .key(format!("provider-{id}"))
            .w_full()
            .center_y()
            .gap(10.0)
            .child(label(chip.as_str(), 12.0, 500.0, chip_ink))
            .child(label(&p.name, 14.0, 600.0, TEXT).truncate());
        if p.auth_type == "oauth" {
            line = line.child(
                row()
                    .px(7.0)
                    .py(2.0)
                    .radius(6.0)
                    .fill(color(WASH))
                    .border_sides([1.0; 4], color(RULE))
                    .child(label(
                        shared_word("gui.settings.providers.subscription", "Subscription").as_str(),
                        11.5,
                        500.0,
                        MUTED,
                    )),
            );
        }
        if !p.configured_models.is_empty() {
            line = line.child(label(
                shared_fill(
                    "gui.settings.providers.n_models",
                    "{n} models",
                    &[("n", &p.configured_models.len().to_string())],
                ),
                12.0,
                450.0,
                MUTED,
            ));
        }
        if let Some(note) = super::probe_note_keyed(
            state,
            &id,
            &format!("onboard-probe-note-{id}"),
            &format!("onboard-probe-recheck-{id}"),
        ) {
            line = line.child(note);
        }
        providers = providers.child(line.child(el().grow(1.0)).child(button(
            &format!("onboard-disconnect-{id}"),
            &shared_word("gui.settings.providers.disconnect", "Disconnect"),
            false,
            !state.provider_busy,
            move |s: &mut State| {
                s.select_provider(&id);
                s.disconnect_provider();
            },
        )));
    }
    let mut roles = card(shared_word(
        "gui.settings.roles.title_card",
        "Model settings",
    ));
    for role in ROLE_IDS {
        if role_visible(state, role) {
            roles = roles.child(role_row(state, role));
            if state.role_picker.as_deref() == Some(role) {
                roles = roles.child(role_picker(state, role));
            }
        }
    }
    let mut body = col()
        .key("onboard-model")
        .w_full()
        .gap(16.0)
        .child(providers)
        .child(roles);
    if form.is_none()
        && let Some(error) = state
            .provider_error
            .as_deref()
            .filter(|text| !text.is_empty())
    {
        body = body.child(
            label(error, 12.5, 500.0, CLAY)
                .key("onboard-provider-error")
                .role("alert")
                .wrap_anywhere(),
        );
    }
    body
}

fn vendor_picker(
    state: &State,
    tool: &'static str,
    id: &str,
    title: &str,
    layer: &mut Vec<El>,
) -> El {
    let vendor = web_vendor(state, tool);
    let open = state.onboard_vendor_menu == Some(tool);
    let key = format!("onboard-{id}-vendor");
    let trigger = row()
        .key(key.clone())
        .role("button")
        .focusable(!state.ext_busy)
        .disabled(state.ext_busy)
        .has_popup(HasPopup::Menu)
        .expanded(open)
        .label(title)
        .center_y()
        .gap(8.0)
        .px(10.0)
        .h(32.0)
        .radius(CTL_R)
        .border_sides([1.0; 4], color(RULE))
        .hover_fill(color(WASH))
        .child(label(web_vendor_label(&vendor), 13.0, 500.0, TEXT))
        .child(glyph(&icons::CHEVRON_DOWN, 11.0, MUTED))
        .on_press(move |s: &mut State| {
            s.onboard_lang_open = false;
            s.onboard_vendor_menu = (!open).then_some(tool);
        });
    let mut menu = rune_kit::Menu::new(key)
        .label(title.to_owned())
        .trigger(trigger)
        .open(open)
        .on_close(|s: &mut State| s.onboard_vendor_menu = None);
    for &choice in web_vendor_choices(tool) {
        menu = menu.item(
            rune_kit::MenuItem::new(web_vendor_label(choice).to_owned())
                .key(format!("onboard-{id}-vendor-{choice}"))
                .checked(vendor == choice)
                .on_select(move |s: &mut State| s.onboard_vendor(tool, choice)),
        );
    }
    menu.build(&raven_kit(light_mode()), layer)
}

fn web_card(state: &State, tool: &'static str, layer: &mut Vec<El>) -> El {
    let search = tool == "web_search";
    let (id, title, vendor_label, edit) = if search {
        (
            "search",
            "gui.settings.setup.web_search",
            "gui.settings.tools.search_vendor",
            &state.onboard_search_key,
        )
    } else {
        (
            "fetch",
            "gui.settings.setup.web_fetch",
            "gui.settings.tools.fetch_vendor",
            &state.onboard_fetch_key,
        )
    };
    let vendor = web_vendor(state, tool);
    let vendor_label = shared_word(vendor_label, "Service");
    let ready = web_key_ready(state, tool);
    let badge = if ready {
        shared_word("gui.settings.setup.ready", "Ready")
    } else {
        shared_word("gui.settings.setup.unset", "Not set")
    };
    let mut body = card(shared_word(title, "Web"))
        .key(format!("onboard-{id}"))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(label(&vendor_label, 13.5, 500.0, TEXT))
                .child(label(badge, 12.0, 500.0, if ready { GREEN } else { MUTED }))
                .child(el().grow(1.0))
                .child(vendor_picker(state, tool, id, &vendor_label, layer)),
        );
    let optional = vendor == "keenable" || (!search && vendor == "jina");
    let name = web_vendor_label(&vendor);
    let mut title = shared_fill(
        "gui.settings.tools.vendor_key",
        "{name} API key",
        &[("name", name)],
    );
    if optional {
        title.push_str(" \u{b7} ");
        title.push_str(&shared_word("gui.settings.roles.optional", "Optional"));
    }
    let mut key_label = row()
        .w_full()
        .center_y()
        .gap(6.0)
        .child(label(&title, 13.0, 500.0, TEXT));
    if let Some(url) = web_vendor_url(&vendor) {
        let get_key = shared_word("gui.settings.get_key", "Get a key");
        key_label = key_label.child(
            row()
                .key(format!("onboard-{id}-help"))
                .role("button")
                .help(get_key.clone())
                .focusable(true)
                .label(get_key.as_str())
                .child(glyph(&icons::LINK_SQUARE, 14.0, MUTED))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| s.open_link(url, tx)),
        );
    }
    let saved = web_key_on_file(state, tool);
    let placeholder = if saved {
        shared_word("gui.settings.key_set_ph", "Key saved")
    } else {
        shared_word("gui.settings.key_ph", "API key")
    };
    let save = if state.ext_busy {
        shared_word("gui.set.checking", "Checking...")
    } else if saved {
        shared_word("gui.settings.update", "Update")
    } else {
        shared_word("gui.save", "Save")
    };
    let mut key_row = row()
        .w_full()
        .center_y()
        .gap(8.0)
        .child(
            text_input(edit, TextStyle::new(13.0, 450.0).lh(19.0))
                .key(format!("onboard-{id}-key"))
                .secure()
                .label(title)
                .grow(1.0)
                .min_w(0.0)
                .h(34.0)
                .px(10.0)
                .color(color(TEXT))
                .radius(CTL_R)
                .fill(color(BASE))
                .border_sides([1.0; 4], color(RULE))
                .placeholder(placeholder, color(MUTED))
                .disabled(state.ext_busy)
                .on_edit(move |s: &mut State| s.onboard_web_key(tool))
                .on_submit(move |s: &mut State, _| s.submit_web_key(tool, false)),
        )
        .child(button(
            &format!("onboard-{id}-save"),
            &save,
            false,
            !state.ext_busy,
            move |s: &mut State| s.submit_web_key(tool, false),
        ));
    if saved {
        key_row = key_row.child(button(
            &format!("onboard-{id}-clear"),
            &shared_word("gui.settings.clear", "Clear"),
            false,
            !state.ext_busy,
            move |s: &mut State| s.submit_web_key(tool, true),
        ));
    }
    body = body.child(key_label).child(key_row);
    if optional {
        let key = if search {
            "gui.settings.setup.search_keyless_hint"
        } else {
            "gui.settings.setup.fetch_keyless_hint"
        };
        body = body
            .child(label(shared_word(key, "No key required."), 12.5, 450.0, MUTED).wrap_anywhere());
    }
    if !saved && !web_borrowed_key(&state.settings_raw, &vendor).is_empty() {
        body = body.child(
            label(
                shared_fill(
                    "gui.settings.tools.borrowed_key",
                    "{name} API key is already set.",
                    &[("name", name)],
                ),
                12.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        );
    }
    body
}

fn agents_step(state: &State) -> El {
    let mut body = col().w_full().gap(14.0).child(
        label(
            shared_word("gui.page.agents_sub", "Connect agents"),
            14.0,
            450.0,
            MUTED,
        )
        .wrap_anywhere(),
    );
    for section in ["avail", "on", "shipped"] {
        let rows: Vec<_> = state
            .onboard_agents()
            .filter(|a| {
                let bucket = if a.own || a.vendored {
                    "shipped"
                } else {
                    crate::app::agent_section(a)
                };
                bucket == section
            })
            .collect();
        if rows.is_empty() && section != "avail" {
            continue;
        }
        let count = rows.len().to_string();
        let title = match section {
            "on" => shared_word("gui.agent.g_on", "Connected"),
            "shipped" => shared_fill("gui.agent.g_shipped", "Built in ({n})", &[("n", &count)]),
            _ => shared_word("gui.agent.g_avail", "Available"),
        };
        let mut group = card(if section == "shipped" {
            title
        } else {
            format!("{title}  {count}")
        });
        if rows.is_empty() {
            let key = if state.extagents_busy {
                "gui.agent.setup_scanning"
            } else {
                "gui.agent.setup_none"
            };
            group = group.child(label(
                shared_word(key, "No agents found"),
                13.0,
                450.0,
                MUTED,
            ));
        }
        for a in rows {
            let name = a.name.clone();
            let shown = crate::app::agent_shown(state, a);
            let install = crate::app::agent_installation_view(state, a);
            let mut info = col()
                .grow(1.0)
                .min_w(0.0)
                .child(label(&a.name, 14.0, 600.0, TEXT));
            if let Some(view) = install.as_ref().filter(|view| !view.label.is_empty()) {
                info = info.child(
                    label(view.label.as_str(), 12.0, 450.0, MUTED)
                        .key(format!("onboard-agent-line-{name}"))
                        .wrap_anywhere(),
                );
            } else if let Some((label_text, why)) = crate::app::agent_row_say(state, a) {
                let said = if why.is_empty() {
                    label_text
                } else {
                    format!("{label_text} \u{b7} {why}")
                };
                info = info.child(
                    label(said.as_str(), 12.0, 450.0, MUTED)
                        .key(format!("onboard-agent-line-{name}"))
                        .wrap_anywhere(),
                );
            } else if !a.description.is_empty() {
                info = info.child(label(&a.description, 12.0, 450.0, MUTED).wrap_anywhere());
            }
            let mut control: Option<El> = None;
            if let Some(view) = install.as_ref().filter(|view| {
                view.action
                    && !state
                        .agent_where
                        .get(&name)
                        .is_some_and(|(machine, _)| !machine.is_empty())
            }) {
                let label_text = if view.busy {
                    view.label.clone()
                } else if view.failed {
                    shared_word("gui.retry", "Retry")
                } else {
                    shared_word("gui.plug.install", "Install")
                };
                let owner = name.clone();
                control = Some(button(
                    &format!("onboard-agent-{name}"),
                    &label_text,
                    false,
                    !view.busy && state.agent_busy.is_none(),
                    move |s: &mut State| s.install_agent(&owner),
                ));
            }
            if control.is_none() {
                control = match shown {
                    crate::app::AgentShown::Pending => None,
                    crate::app::AgentShown::Failed => {
                        let owner = name.clone();
                        Some(button(
                            &format!("onboard-agent-{name}"),
                            &shared_word("gui.retry", "Retry"),
                            false,
                            state.agent_busy.is_none(),
                            move |s: &mut State| s.retry_agent(&owner),
                        ))
                    }
                    crate::app::AgentShown::Missing => {
                        let owner = name.clone();
                        Some(button(
                            &format!("onboard-agent-{name}"),
                            &shared_word("gui.agent.go_install", "Go install"),
                            false,
                            state.agent_busy.is_none(),
                            move |s: &mut State| s.open_agent(&owner),
                        ))
                    }
                    crate::app::AgentShown::On => {
                        if a.builtin {
                            None
                        } else {
                            let owner = name.clone();
                            Some(button(
                                &format!("onboard-agent-{name}"),
                                &shared_word("gui.agent.disconnect", "Disconnect"),
                                false,
                                state.agent_busy.is_none(),
                                move |s: &mut State| s.toggle_agent(&owner, false),
                            ))
                        }
                    }
                    _ if crate::app::agent_stage(a) == "unauthorized" => {
                        let text = shared_word("gui.agent.unauthorized", "Sign-in needed");
                        let control = button(
                            &format!("onboard-agent-{name}"),
                            &text,
                            false,
                            false,
                            |_s: &mut State| {},
                        );
                        Some(control)
                    }
                    _ => {
                        let owner = name.clone();
                        Some(button(
                            &format!("onboard-agent-{name}"),
                            &shared_word("gui.agent.connect", "Connect"),
                            false,
                            state.agent_busy.is_none(),
                            move |s: &mut State| s.connect_agent_row(&owner),
                        ))
                    }
                };
            }
            let mut row_el = row().w_full().center_y().gap(10.0).child(info);
            if let Some(control) = control {
                row_el = row_el.child(control);
            }
            group = group.child(row_el);
        }
        body = body.child(group);
    }
    body
}

fn sync_step(state: &State) -> El {
    let mut body = card(shared_word("gui.onb.sync_title", "Import agent data")).key("onboard-sync");
    if state.onboard_syncable().next().is_none() {
        return body.child(label(
            shared_word("gui.onb.sync_empty", "Nothing to import"),
            13.0,
            450.0,
            MUTED,
        ));
    }
    if role_value(state, "embedding").is_none() {
        body = body
            .child(
                label(
                    shared_word("gui.onb.sync_needs_memory", "Choose an embedding model"),
                    13.0,
                    500.0,
                    TEXT,
                )
                .wrap_anywhere(),
            )
            .child(role_row(state, "embedding"));
        if state.role_picker.as_deref() == Some("embedding") {
            body = body.child(role_picker(state, "embedding"));
        }
    }
    for (a, platform) in state.onboard_sources() {
        let mut words = col()
            .grow(1.0)
            .gap(4.0)
            .child(label(&a.name, 14.0, 600.0, TEXT));
        let control = if let Some(p) = platform.filter(|p| p.scannable) {
            let mut note = shared_fill(
                "gui.onb.sync_counts",
                "{files} memory files",
                &[("files", &p.memory_files.to_string())],
            );
            if p.skills > 0 {
                note.push_str(" \u{b7} ");
                note.push_str(&shared_fill(
                    "gui.onb.sync_skills",
                    "{n} skills",
                    &[("n", &p.skills.to_string())],
                ));
            }
            words = words.child(label(note, 12.5, 450.0, MUTED));
            let id = p.platform.clone();
            switch_control(
                &format!("onboard-sync-{id}"),
                state.onboard_sync_pick.contains(&id),
                &a.name,
                !state.onboard_busy,
                move |s| s.onboard_toggle_sync(&id),
            )
        } else {
            label(
                shared_word("gui.onb.sync_unsupported", "Coming soon"),
                12.0,
                500.0,
                MUTED,
            )
        };
        body = body.child(
            row()
                .w_full()
                .center_y()
                .py(8.0)
                .child(words)
                .child(control),
        );
    }
    body
}

fn strip(state: &State, narrow: bool, width: f32) -> El {
    let mut steps = row()
        .key("onboard-steps")
        .role("navigation")
        .label(shared_word("gui.onb.steps", "Setup steps"))
        .w(width)
        .min_w(0.0)
        .center_y()
        .gap(if narrow { 4.0 } else { 10.0 });
    for index in 0..state.onboard_steps() {
        let name = match index {
            0 => shared_word("gui.onb.step_model", "Model"),
            1 => shared_word("gui.onb.step_search", "Search"),
            2 => shared_word("gui.onb.step_agents", "Agent connector"),
            _ => shared_word("gui.onb.step_sync", "Data sync"),
        };
        let current = state.onboard_step == index;
        let past = state.onboard_step > index;
        let skipped = past && state.onboard_skipped[index as usize];
        let done = past && !skipped;
        let status = if current {
            "current"
        } else if skipped {
            "skipped"
        } else if done {
            "done"
        } else {
            "upcoming"
        };
        if index > 0 {
            steps = steps.child(
                el().grow(1.0)
                    .min_w(if narrow { 4.0 } else { 24.0 })
                    .h(2.0)
                    .radius(1.0)
                    .fill(color(if state.onboard_step >= index {
                        GREEN
                    } else {
                        RULE
                    })),
            );
        }
        let dot = el()
            .size(20.0, 20.0)
            .radius(10.0)
            .center()
            .border_sides(
                [1.5; 4],
                color(if current {
                    FOCUS_WARM
                } else if done {
                    GREEN
                } else {
                    RULE
                }),
            )
            .fill(color(if current { AMBER_DP } else { BASE }))
            .child(if done {
                glyph(&icons::CHECK, 11.0, GREEN)
            } else {
                label(
                    if skipped {
                        "-".to_owned()
                    } else {
                        (index + 1).to_string()
                    },
                    10.5,
                    700.0,
                    if current { GOLD } else { FAINT },
                )
            });
        let mut item = row()
            .key(format!("onboard-step-{index}-{status}"))
            .label(&name)
            .center_y()
            .gap(8.0)
            .child(dot);
        if !narrow || current {
            item = item.child(label(
                name,
                13.5,
                if current { 600.0 } else { 450.0 },
                if done || current { TEXT } else { FAINT },
            ));
        }
        steps = steps.child(item);
    }
    steps
}

fn footer(state: &State) -> El {
    let busy = state.onboard_busy;
    let done = state.onboard_step_done();
    let last = state.onboard_step + 1 == state.onboard_steps();
    let primary = if !last {
        shared_word("gui.onb.next", "Next")
    } else if state.onboard_step == 3 && state.onboard_syncable().next().is_some() {
        shared_word("gui.onb.start_sync", "Start sync")
    } else {
        shared_word("gui.onb.enter", "Start chatting")
    };
    let mut line = row().w_full().max_w(760.0).center_y().gap(10.0).py(13.0);
    if state.onboard_step > 0 {
        line = line.child(button(
            "onboard-back",
            &shared_word("gui.onb.back", "Back"),
            false,
            !busy,
            State::onboard_back,
        ));
    }
    let warning = state.onboard_status.clone().or_else(|| {
        state
            .onboard_restart
            .then(|| shared_word("gui.onb.restart", "Restart the gateway to start chatting."))
    });
    if let Some(message) = warning {
        line = line.child(
            label(message, 12.5, 500.0, ERROR)
                .key("onboard-error")
                .role("alert")
                .grow(1.0)
                .min_w(0.0)
                .wrap_anywhere(),
        );
    } else {
        line = line.child(el().grow(1.0));
    }
    if state.onboard_step >= 2 {
        line = line.child(button(
            "onboard-skip",
            &shared_word("gui.onb.skip", "Skip"),
            false,
            !done && !busy,
            State::onboard_skip,
        ));
    }
    line = line.child(button(
        if last {
            "onboard-finish"
        } else {
            "onboard-next"
        },
        &primary,
        true,
        done && !busy,
        State::onboard_next,
    ));
    row()
        .center()
        .w_full()
        .px(24.0)
        .fill(color(PANEL))
        .child(line)
}

fn onboard_web_wait() -> El {
    let label_text = shared_word("gui.settings.loading", "Loading");
    let mut wait = col()
        .key("onboard-web-wait")
        .role("status")
        .label(label_text)
        .w_full()
        .gap(16.0);
    for card_index in 0..2 {
        let mut card = col()
            .key(format!("onboard-wait-card-{card_index}"))
            .w_full()
            .radius(12.0)
            .fill(color(PANEL))
            .border_sides([1.0; 4], color(RULE))
            .padding(16.0)
            .gap(12.0)
            .child(el().w(140.0).h(13.0).radius(4.0).fill(color(RAISED)));
        for row_index in 0..2 {
            let width = 0.44 + ((row_index * 23) % 38) as f32 / 100.0;
            card = card.child(
                row()
                    .w_full()
                    .center_y()
                    .justify_between()
                    .child(el().w_frac(width).h(11.0).radius(4.0).fill(color(RAISED)))
                    .child(el().w(190.0).h(22.0).radius(6.0).fill(color(RAISED))),
            );
        }
        wait = wait.child(card);
    }
    wait
}

pub(super) fn onboard_page(state: &State, layout: Layout) -> (El, Vec<El>) {
    let (lang, mut layer) = onboard_lang(state);
    let narrow = layout.width < if state.onboard_full { 820.0 } else { 600.0 };
    let mut header = row()
        .w_full()
        .h(56.0)
        .px(if narrow { 10.0 } else { 24.0 })
        .center_y()
        .gap(if narrow { 8.0 } else { 16.0 });
    if !narrow {
        header = header.child(row().grow(1.0).child(label("Raven", 15.0, 600.0, TEXT)));
    }
    let width = if narrow {
        (layout.width - 100.0).max(160.0)
    } else {
        (layout.width - 240.0).min(if state.onboard_full { 600.0 } else { 480.0 })
    };
    header = header.child(strip(state, narrow, width)).child(if narrow {
        lang
    } else {
        row().grow(1.0).justify_end().child(lang)
    });
    let step = match state.onboard_step {
        0 => model_step(state, &mut layer),
        1 if state.roles_busy && state.settings_raw.is_empty() => onboard_web_wait(),
        1 => col()
            .w_full()
            .gap(16.0)
            .child(web_card(state, "web_search", &mut layer))
            .child(web_card(state, "web_fetch", &mut layer)),
        2 => agents_step(state),
        _ => sync_step(state),
    };
    let content = col()
        .key(format!("onboard-main-{}", state.onboard_step))
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .px(if narrow { 12.0 } else { 24.0 })
        .pt(26.0)
        .pb(36.0)
        .scroll(ScrollSpec::default())
        .child(
            row()
                .w_full()
                .justify_center()
                .child(col().w_full().max_w(760.0).child(step)),
        )
        .scroll_bar_styled(overlay_bar());
    let page = col()
        .key("onboard-page")
        .w_full()
        .h_full()
        .fill(color(BASE))
        .child(header)
        .child(el().w_full().h(1.0).fill(color(RULE)))
        .child(content)
        .child(el().w_full().h(1.0).fill(color(RULE)))
        .child(footer(state));
    let page = if state.onboard_closing {
        let elapsed = (state.clock_s - (state.onboard_close_at - 0.5)).clamp(0.0, 0.5);
        page.opacity((1.0 - elapsed / 0.5) as f32)
    } else {
        page
    };
    (page, layer)
}
fn onboard_lang(state: &State) -> (El, Vec<El>) {
    let kit = raven_kit(light_mode());
    let mut layer = Vec::new();
    let title = if state.language == "zh" {
        shared_word("gui.onb.lang_zh", "Chinese")
    } else {
        shared_word("gui.onb.lang_en", "EN")
    };
    let trigger = row()
        .key("onboard-lang-button")
        .role("button")
        .has_popup(HasPopup::Menu)
        .expanded(state.onboard_lang_open)
        .label(shared_word("gui.onb.lang", "Language"))
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .h(30.0)
        .px(10.0)
        .gap(6.0)
        .radius(CTL_R)
        .hover_fill(color(WASH))
        .child(label(title.as_str(), 12.5, 600.0, TEXT))
        .child(glyph(&icons::CHEVRON_DOWN, 11.0, MUTED))
        .on_press(|s: &mut State| s.toggle_onboard_lang());
    let menu = rune_kit::Menu::new("onboard-lang")
        .label(shared_word("gui.onb.lang", "Language"))
        .item(
            rune_kit::MenuItem::new(shared_word("gui.onb.lang_zh", "Chinese"))
                .key("onboard-lang-zh")
                .checked(state.language == "zh")
                .on_select(|s: &mut State| {
                    s.onboard_lang_open = false;
                    if s.language != "zh" {
                        s.set_language("zh");
                    }
                }),
        )
        .item(
            rune_kit::MenuItem::new(shared_word("gui.onb.lang_en_name", "English"))
                .key("onboard-lang-en")
                .checked(state.language == "en")
                .on_select(|s: &mut State| {
                    s.onboard_lang_open = false;
                    if s.language != "en" {
                        s.set_language("en");
                    }
                }),
        )
        .trigger(trigger)
        .open(state.onboard_lang_open)
        .on_close(|s: &mut State| s.onboard_lang_open = false);
    let trigger = menu.build(&kit, &mut layer);
    (trigger, layer)
}
