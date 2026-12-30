//! MCP server settings and authentication state.

use super::*;
use serde_json::json;

fn reply_with_fields() -> PlughubDetailReply {
    PlughubDetailReply {
        item: json!({
            "contributes": [
                {"kind": "skill"},
                {"kind": "mcp",
                 "connection": {"url": "https://mcp.example/sse"},
                 "auth": {"fields": [
                     {"key": "api_key", "label": {"en": "API Key", "zh": "API \u{5bc6}\u{94a5}"}, "help_url": "https://mcp.example/keys"},
                     {"key": "org", "label": "Organization"}
                 ]},
                 "tools_preview": ["search", "fetch"]}
            ]
        }),
        installed: false,
    }
}

#[test]
fn the_market_detail_yields_fields_address_and_tools() {
    let detail = parse_mcp_detail(&reply_with_fields(), false);
    assert!(detail.known);
    assert_eq!(detail.address.as_deref(), Some("https://mcp.example/sse"));
    assert_eq!(detail.tools, vec!["search", "fetch"]);
    assert_eq!(detail.fields.len(), 2);
    assert_eq!(detail.fields[0].key, "api_key");
    assert_eq!(detail.fields[0].label, "API Key");
    assert_eq!(
        detail.fields[0].help_url.as_deref(),
        Some("https://mcp.example/keys")
    );
    assert_eq!(detail.fields[1].label, "Organization");
    let zh = parse_mcp_detail(&reply_with_fields(), true);
    assert_eq!(zh.fields[0].label, "API \u{5bc6}\u{94a5}");
}

#[test]
fn a_command_connection_reads_as_one_line() {
    let reply = PlughubDetailReply {
        item: json!({"contributes": [{"kind": "mcp", "connection": {"command": "npx", "args": ["-y", "docs-mcp"]}}]}),
        installed: false,
    };
    let detail = parse_mcp_detail(&reply, false);
    assert_eq!(detail.address.as_deref(), Some("npx -y docs-mcp"));
    assert!(detail.fields.is_empty());
}

#[test]
fn opening_a_server_loads_its_detail() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.open_mcp_detail("docs");
    let action = actions.try_recv().expect("the detail is asked for");
    let Action::LoadMcpDetail { name } = action else {
        panic!("the action loads MCP detail");
    };
    assert_eq!(name, "docs");
    assert!(state.mcp_detail_open);
    assert!(state.mcp_detail_busy);
    state.apply(
        Update::McpDetail(Box::new(reply_with_fields())),
        &mut Tx::default(),
    );
    let detail = state.mcp_detail.as_ref().expect("the detail is stored");
    assert_eq!(detail.fields.len(), 2);
    assert_eq!(state.mcp_field_inputs.len(), 2);
    assert!(!state.mcp_detail_busy);
}

#[test]
fn saving_a_field_sends_the_typed_value_and_clearing_sends_empty() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.mcp_detail = Some(McpDetailInfo {
        known: true,
        fields: vec![McpAuthField {
            key: "api_key".into(),
            label: "API Key".into(),
            help_url: None,
        }],
        address: None,
        tools: Vec::new(),
    });
    state.mcp_field_inputs = vec![TextEdit::new("  secret  ")];
    state.submit_mcp_field("docs", 0, false);
    let action = actions.try_recv().expect("the configure is dispatched");
    let Action::ConfigureMcp { name, form } = action else {
        panic!("the action configures a server");
    };
    assert_eq!(name, "docs");
    assert_eq!(form.get("api_key").and_then(Value::as_str), Some("secret"));
    assert!(state.ext_busy);
    state.ext_busy = false;
    state.submit_mcp_field("docs", 0, true);
    let action = actions.try_recv().expect("the clear is dispatched");
    let Action::ConfigureMcp { form, .. } = action else {
        panic!("the action configures a server");
    };
    assert_eq!(form.get("api_key").and_then(Value::as_str), Some(""));
}

#[test]
fn an_empty_field_is_not_saved() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.mcp_detail = Some(McpDetailInfo {
        known: true,
        fields: vec![McpAuthField {
            key: "api_key".into(),
            label: "API Key".into(),
            help_url: None,
        }],
        address: None,
        tools: Vec::new(),
    });
    state.mcp_field_inputs = vec![TextEdit::new("   ")];
    state.submit_mcp_field("docs", 0, false);
    assert!(actions.try_recv().is_err());
    assert!(state.ext_status.is_some());
}

#[test]
fn revoking_drops_the_stored_link_first() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state
        .ext_auth_urls
        .insert("docs".into(), "https://example.test/auth".into());
    state.revoke_mcp_auth("docs");
    assert!(!state.ext_auth_urls.contains_key("docs"));
    let action = actions.try_recv().expect("the revoke is dispatched");
    let Action::RevokeMcpAuth { name } = action else {
        panic!("the action revokes MCP auth");
    };
    assert_eq!(name, "docs");
}
