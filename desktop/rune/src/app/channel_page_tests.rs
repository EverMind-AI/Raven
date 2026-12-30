//! Tests for channel page behavior.

use super::*;

fn row(name: &str) -> ChannelRow {
    ChannelRow {
        name: name.into(),
        enabled: false,
        configured: true,
        missing: Vec::new(),
        fields: Vec::new(),
        running: None,
        connected: None,
        qr_login: None,
        error: None,
        cannot_start: false,
        cannot_start_reason: None,
    }
}

fn required(key: &str) -> ChannelField {
    ChannelField {
        key: key.into(),
        label: key.into(),
        required: true,
        secret: false,
        set: false,
    }
}

#[test]
fn a_channel_that_receives_is_live_and_leads_the_list() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    let mut live = row("slack");
    live.enabled = true;
    live.running = Some(true);
    live.connected = Some(true);
    let mut waiting = row("telegram");
    waiting.enabled = true;
    waiting.running = Some(true);
    waiting.connected = Some(false);
    state.channels = Some(vec![waiting.clone(), live.clone()]);
    state.channels_gateway = true;
    assert_eq!(channel_conn_state(&row("slack")), ChannelConnState::Off);
    assert_eq!(channel_shown(&live, true), ChannelShown::Live);
    assert_eq!(channel_shown(&waiting, true), ChannelShown::Idle);
    let visible = state.visible_channels();
    assert_eq!(visible[0].name, "slack");
    assert_eq!(visible.len(), 2);
}

#[test]
fn the_entrances_in_trouble_come_before_the_ones_still_to_get_in() {
    let mut state = State::default();
    let mut broken = row("feishu");
    broken.enabled = true;
    broken.running = Some(false);
    broken.fields = vec![required("app_id"), required("app_secret")];
    let mut idle = row("telegram");
    idle.fields = vec![required("bot_token")];
    state.channels = Some(vec![idle, broken]);
    state.channels_gateway = true;
    let visible = state.visible_channels();
    assert_eq!(visible[0].name, "feishu");
    assert_eq!(visible[1].name, "telegram");
}

#[test]
fn a_host_that_is_not_running_leaves_no_entrance_in_trouble() {
    let mut broken = row("feishu");
    broken.enabled = true;
    broken.running = Some(false);
    assert_eq!(channel_shown(&broken, true), ChannelShown::Broken);
    assert_eq!(channel_shown(&broken, false), ChannelShown::Idle);
}

#[test]
fn a_scan_login_entrance_costs_nothing() {
    let mut scan = row("weixin");
    scan.enabled = true;
    scan.qr_login = Some(true);
    let mut keyed = row("telegram");
    keyed.fields = vec![required("bot_token")];
    assert!(channel_scan_login(&scan));
    assert!(!channel_scan_login(&keyed));
    assert_eq!(channel_cost(&scan), 0);
    assert_eq!(channel_cost(&keyed), 1);
}

#[test]
fn the_tabs_count_and_filter_what_they_hold() {
    let mut state = State::default();
    let mut live = row("slack");
    live.enabled = true;
    live.running = Some(true);
    let mut off = row("telegram");
    off.enabled = false;
    state.channels = Some(vec![live, off]);
    state.channels_gateway = true;
    let counts = state.channel_counts();
    assert_eq!(counts.all, 2);
    assert_eq!(counts.on, 1);
    assert_eq!(counts.off, 1);
    state.set_channel_tab(ChannelTab::On);
    let on = state.visible_channels();
    assert_eq!(on.len(), 1);
    assert_eq!(on[0].name, "slack");
    state.set_channel_tab(ChannelTab::Off);
    let off = state.visible_channels();
    assert_eq!(off.len(), 1);
    assert_eq!(off[0].name, "telegram");
}

#[test]
fn a_row_says_what_to_do_about_the_entrance() {
    crate::i18n::set_language("en");
    let mut keyed = row("telegram");
    keyed.missing = vec!["bot_token".into()];
    keyed.fields = vec![required("bot_token")];
    assert_eq!(channel_line(&keyed, true), "1 credentials still needed");
    assert_eq!(channel_foot(&keyed, true), "Not connected");
    let mut scan = row("weixin");
    scan.enabled = true;
    scan.qr_login = Some(true);
    assert_eq!(
        channel_line(&scan, true),
        "Sign in by scanning a code with your phone"
    );
    let mut broken = row("qq");
    broken.enabled = true;
    broken.cannot_start = true;
    broken.cannot_start_reason = Some("qq-bot is not installed".into());
    assert_eq!(
        channel_line(&broken, true),
        "Cannot start: qq-bot is not installed"
    );
    assert_eq!(channel_foot(&broken, true), "Connection problem");
}

#[test]
fn a_field_read_that_failed_is_not_a_channel_in_trouble() {
    crate::i18n::set_language("en");
    let mut unreadable = row("matrix");
    unreadable.error = Some("the schema could not be read".into());
    assert_eq!(
        channel_line(&unreadable, true),
        "Couldn't read this channel's fields"
    );
    assert!(!channel_scan_login(&unreadable));
}

#[test]
fn the_sign_in_panel_opens_and_closes_again() {
    let mut state = State::default();
    state.open_channel_qr("weixin");
    assert_eq!(state.channel_qr_name.as_deref(), Some("weixin"));
    state.close_channel_qr();
    assert!(state.channel_qr_name.is_none());
}

#[test]
fn a_closed_sign_in_panel_is_not_read_again() {
    let mut state = State::default();
    assert!(!state.poll_channel_qr(10.0), "a closed panel is not read");
    state.open_channel_qr("weixin");
    assert!(
        !state.poll_channel_qr(10.0),
        "a panel with no gateway to ask is not read"
    );
}

#[test]
fn the_console_of_a_channel_is_where_its_credentials_come_from() {
    assert_eq!(
        channel_console_url("slack"),
        Some("https://api.slack.com/apps")
    );
    assert_eq!(
        channel_console_url("telegram"),
        Some("https://t.me/BotFather")
    );
    assert_eq!(channel_console_url("email"), None);
}

#[test]
fn the_mail_fields_are_split_into_receiving_and_sending() {
    let edits = vec![
        ChannelEdit {
            key: "imap_host".into(),
            label: "IMAP host".into(),
            required: true,
            secret: false,
            stored: false,
            value: TextEdit::new(""),
        },
        ChannelEdit {
            key: "smtp_host".into(),
            label: "SMTP host".into(),
            required: false,
            secret: false,
            stored: false,
            value: TextEdit::new(""),
        },
        ChannelEdit {
            key: "port".into(),
            label: "Port".into(),
            required: false,
            secret: false,
            stored: false,
            value: TextEdit::new(""),
        },
    ];
    let groups = channel_edit_groups("email", &edits);
    assert_eq!(groups.len(), 3);
    assert_eq!(groups[0].0, None);
    assert_eq!(groups[1].0, Some(("imap_", "Receiving (IMAP)")));
    assert_eq!(groups[2].0, Some(("smtp_", "Sending (SMTP)")));
    assert_eq!(groups[1].1.len(), 1);
    let plain = channel_edit_groups("slack", &edits);
    assert_eq!(plain.len(), 1);
    assert_eq!(plain[0].0, None);
}

#[test]
fn the_demo_scene_shows_a_sign_in_code() {
    let mut state = State::default();
    state.demo();
    let qr = state
        .channel_qr
        .as_ref()
        .expect("the demo scene holds a code");
    assert_eq!(qr.phase, ChannelQrPhase::Scan);
    assert!(qr.image.is_some());
}

#[test]
fn the_demo_scene_shows_a_channel_of_every_shape() {
    let mut state = State::default();
    state.demo();
    let counts = state.channel_counts();
    assert_eq!(counts.all, 6);
    assert_eq!(counts.on, 1);
    assert_eq!(counts.off, 5);
    let visible = state.visible_channels();
    let names = visible
        .iter()
        .map(|row| row.name.as_str())
        .collect::<Vec<&str>>();
    assert_eq!(
        names,
        vec!["slack", "qq", "feishu", "weixin", "telegram", "email"]
    );
}
