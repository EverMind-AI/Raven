//! Tool configuration and plugin state.

use super::*;

fn state_with(settings: Value) -> State {
    let mut state = State::default();
    state.settings_raw = serde_json::from_value(settings).expect("settings parse");
    state
}

#[test]
fn the_default_web_vendors_are_serper_and_jina() {
    let state = State::default();
    assert_eq!(web_vendor(&state, "web_search"), "serper");
    assert_eq!(web_vendor(&state, "web_fetch"), "jina");
    assert!(!web_key_ready(&state, "web_search"));
    assert!(web_key_ready(&state, "web_fetch"));
}

#[test]
fn a_saved_key_or_a_keyless_vendor_readies_a_web_tool() {
    let keyless = state_with(json!({
        "tools": {"web": {"search": {"provider": "keenable"}}}
    }));
    assert!(web_key_ready(&keyless, "web_search"));

    let keyed = state_with(json!({
        "tools": {"web": {"search": {"provider": "tavily"}, "providers": {"tavily": {"apiKey": "tv"}}}}
    }));
    assert!(web_key_ready(&keyed, "web_search"));

    let legacy = state_with(json!({
        "tools": {"web": {"search": {"provider": "serper", "apiKey": "old"}}}
    }));
    assert!(web_key_on_file(&legacy, "web_search"));
    assert!(web_key_ready(&legacy, "web_search"));

    let borrowed = state_with(json!({
        "tools": {"web": {"search": {"provider": "deepseek"}}},
        "providers": {"deepseek": {"apiKey": "ds"}}
    }));
    assert!(web_key_ready(&borrowed, "web_search"));

    let foreign = state_with(json!({
        "tools": {"web": {"search": {"provider": "deepseek"}}},
        "providers": {"deepseek": {"apiKey": "ds", "apiBase": "https://proxy.example/v1"}}
    }));
    assert!(!web_key_ready(&foreign, "web_search"));
}

#[test]
fn choosing_a_vendor_writes_the_provider_setting() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.submit_web_vendor("web_search", "tavily");
    let action = actions.try_recv().expect("the vendor write is dispatched");
    let Action::SetWebVendor { tool, vendor } = action else {
        panic!("the action chooses a web vendor");
    };
    assert_eq!(tool, "web_search");
    assert_eq!(vendor, "tavily");
    assert!(state.ext_busy);
}

#[test]
fn saving_a_key_writes_the_slot_and_clearing_retires_legacy() {
    let mut state = state_with(json!({
        "tools": {"web": {"search": {"provider": "serper", "apiKey": "old"}}}
    }));
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.web_key_input = TextEdit::new("  fresh  ");
    state.submit_web_key("web_search", false);
    let action = actions.try_recv().expect("the key write is dispatched");
    let Action::SetWebKeys { writes, cleared } = action else {
        panic!("the action saves a web key");
    };
    assert!(!cleared);
    assert_eq!(
        writes,
        vec![(
            "tools.web.providers.serper.apiKey".to_owned(),
            "fresh".to_owned()
        )]
    );
    state.ext_busy = false;
    state.settings_raw = serde_json::from_value(json!({
        "tools": {
            "web": {
                "search": {"provider": "serper", "apiKey": "old"},
                "providers": {"serper": {"apiKey": "fresh"}}
            }
        }
    }))
    .expect("settings parse");
    state.submit_web_key("web_search", true);
    let action = actions.try_recv().expect("the clear is dispatched");
    let Action::SetWebKeys { writes, cleared } = action else {
        panic!("the action clears a web key");
    };
    assert!(cleared);
    assert!(
        writes
            .iter()
            .any(|(key, value)| { key == "tools.web.providers.serper.apiKey" && value.is_empty() })
    );
    assert!(
        writes
            .iter()
            .any(|(key, value)| { key == "tools.web.search.apiKey" && value.is_empty() })
    );
}

#[test]
fn the_vendor_tables_name_their_labels_and_key_pages() {
    assert!(web_vendor_choices("web_search").contains(&"deepseek"));
    assert!(!web_vendor_choices("web_fetch").contains(&"serper"));
    assert_eq!(web_vendor_label("jina"), "Jina Reader");
    assert_eq!(web_vendor_label("other"), "other");
    assert_eq!(web_vendor_url("serper"), Some("https://serper.dev"));
    assert!(web_vendor_serves_pictures("serper"));
    assert!(!web_vendor_serves_pictures("tavily"));
}

#[test]
fn tool_blockers_read_web_keys_and_media_roles() {
    let state = State::default();
    assert_eq!(tool_blocker(&state, "web_search"), "key");
    assert_eq!(tool_blocker(&state, "image_generate"), "model");
    assert_eq!(tool_blocker(&state, "read_file"), "");
    assert_eq!(tool_role_of("text_to_speech"), Some("speech"));
    assert_eq!(tool_role_of("read_file"), None);

    let mut media = state;
    media.settings_raw = serde_json::from_value(json!({
        "tools": {"media": {"image": {"model": "img-1", "provider": ""}}}
    }))
    .expect("settings parse");
    assert_eq!(tool_blocker(&media, "image_generate"), "");
}

#[test]
fn opening_a_tool_detail_prepares_and_clears_its_page() {
    let mut state = State::default();
    state.open_tool_detail("web_search");
    assert!(state.tool_detail_open);
    assert_eq!(state.tool_detail_name, "web_search");
    assert!(state.web_key_input.text.is_empty());
    state.close_tool_detail();
    assert!(!state.tool_detail_open);
    assert!(state.tool_detail_name.is_empty());
}

#[test]
fn a_chat_prompt_closes_pages_and_keeps_drafts() {
    let mut state = State::default();
    state.skills_open = true;
    state.plugin_detail_open = true;
    state.mcp_detail_open = true;
    state.composer = TextEdit::new("Draft");
    state.add_chat_prompt("Lead-in");
    assert!(!state.skills_open);
    assert!(!state.plugin_detail_open);
    assert!(!state.mcp_detail_open);
    assert_eq!(state.composer.text, "Draft\n\nLead-in\n");
}

#[test]
fn opening_a_package_detail_shows_and_clears_it() {
    let mut state = State::default();
    state.open_plugin_detail("acme-pack");
    assert!(state.plugin_detail_open);
    assert_eq!(state.plugin_detail_name, "acme-pack");
    state.close_plugin_detail();
    assert!(!state.plugin_detail_open);
    assert!(state.plugin_detail_name.is_empty());
}
