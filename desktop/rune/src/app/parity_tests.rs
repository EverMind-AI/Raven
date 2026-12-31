//! State and interaction parity with the web client.

use super::*;
use crate::protocol::{FileWritten, TurnEvent};

fn online_state() -> State {
    let mut state = State::default();
    state.connection = Connection::Online;
    state.selected = Some(Session::new("s1".into(), "Session one"));
    state.running = true;
    state.turn = Some("turn-1".into());
    state
}

#[test]
fn queued_messages_can_be_edited_removed_and_drain_after_the_turn() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.composer = TextEdit::new("second");
    state.queue_message();
    assert_eq!(state.queued_for(Some("s1"))[0].text, "second");
    assert!(state.composer.text.is_empty());
    state.composer = TextEdit::new("third");
    state.queue_message();
    assert_eq!(state.queued_for(Some("s1")).len(), 2);

    state.begin_edit_queued(0);
    assert_eq!(state.queue_edit_text.text, "second");
    state.queue_edit_text = TextEdit::new("second edited");
    state.commit_queue_edit();
    assert_eq!(state.queued_for(Some("s1"))[0].text, "second edited");
    state.remove_queued(1);
    assert_eq!(state.queued_for(Some("s1")).len(), 1);
    assert_eq!(state.queued_for(Some("s1"))[0].text, "second edited");

    state.event(TurnEvent::Complete {
        turn_id: "turn-1".into(),
        target: None,
        usage: None,
    });
    assert!(state.queued_for(Some("s1")).is_empty());
    let mut sent = None;
    while let Ok(action) = actions.try_recv() {
        if let Action::Send {
            session,
            text,
            inject,
            ..
        } = action
        {
            sent = Some((session, text, inject));
            break;
        }
    }
    let (session, text, inject) = sent.expect("expected the queued message to be sent");
    assert_eq!(session, "s1");
    assert_eq!(text, "second edited");
    assert!(!inject);
    assert!(state.sending);
}

#[test]
fn tool_completion_adds_a_transcript_card_with_file_changes() {
    let mut state = online_state();
    state.event(TurnEvent::Tool {
        tool_call_id: "call-1".into(),
        name: "write_file".into(),
        arguments: serde_json::from_value(json!({"path": "/tmp/notes.md"})).expect("the arguments"),
        display: None,
    });
    state.event(TurnEvent::ToolDone {
        tool_call_id: "call-1".into(),
        result_preview: String::new(),
        truncated: false,
        ok: true,
        metadata: None,
        diff: Some("--- a/notes.md\n+++ b/notes.md\n+hello".into()),
        file_change: None,
        file_removed: None,
        file_written: Some(vec![FileWritten {
            path: "/tmp/notes.md".into(),
            created: false,
            added: Some(1),
            removed: Some(0),
            diff: Some("@@ -0,0 +1 @@\n+hello".into()),
        }]),
    });
    let entry = state.entries.last().expect("tool card");
    assert!(entry.role == Role::Tool);
    let call = entry.tool.as_ref().expect("the tool call");
    assert_eq!(call.name, "write_file");
    assert_eq!(call.label, "tmp/notes.md");
    assert_eq!(call.changes.len(), 1);
    assert_eq!(call.changes[0].path, "/tmp/notes.md");
    assert_eq!(call.changes[0].added, 1);
    assert!(call.diff.contains("+hello"));
}

#[test]
fn a_call_carries_the_passages_its_search_found() {
    let mut state = online_state();
    state.event(TurnEvent::Tool {
        tool_call_id: "call-1".into(),
        name: "knowledge_search".into(),
        arguments: serde_json::from_value(json!({ "query": "release checklist" }))
            .expect("the arguments"),
        display: None,
    });
    state.event(TurnEvent::ToolDone {
        tool_call_id: "call-1".into(),
        result_preview: "[1] release-notes.md, page 1".into(),
        truncated: false,
        ok: true,
        metadata: Some(json!({
            "knowledge_hits": [
                {
                    "base_id": "demo",
                    "document_id": "doc-1",
                    "source": "release-notes.md",
                    "page": 1,
                    "chunk_index": 0
                }
            ]
        })),
        diff: None,
        file_change: None,
        file_removed: None,
        file_written: None,
    });
    let entry = state.entries.last().expect("tool card");
    let call = entry.tool.as_ref().expect("the tool call");
    assert_eq!(call.citations.len(), 1);
    assert_eq!(call.citations[0].document_id, "doc-1");
}

#[test]
fn export_download_urls_resolve_and_queue_once_per_job() {
    let mut state = online_state();
    state.origin = "http://127.0.0.1:18792".into();
    assert_eq!(
        state.resolve_download_url("/trajectory/export/download?token=abc"),
        "http://127.0.0.1:18792/trajectory/export/download?token=abc"
    );
    assert_eq!(
        state.resolve_download_url("https://example.invalid/file.zip"),
        "https://example.invalid/file.zip"
    );
    let mut status = TrajectoryExportStatus {
        job_id: "job-1".into(),
        state: "done".into(),
        phase: "done".into(),
        file_name: "Plan.zip".into(),
        download_url: Some("/trajectory/export/download?token=abc".into()),
        size_bytes: Some(2048),
        counts: None,
        error: None,
    };
    state.queue_export_download(false, &status);
    state.queue_export_download(false, &status);
    assert_eq!(
        state.take_downloads(),
        vec![(
            "http://127.0.0.1:18792/trajectory/export/download?token=abc".to_string(),
            "Plan.zip".to_string()
        )]
    );
    status.job_id = "job-2".into();
    status.state = "running".into();
    status.download_url = None;
    state.queue_export_download(false, &status);
    assert!(state.take_downloads().is_empty());
    status.state = "done".into();
    status.download_url = Some("/trajectory/export/download?token=def".into());
    state.queue_export_download(true, &status);
    assert_eq!(
        state.take_downloads(),
        vec![(
            "http://127.0.0.1:18792/trajectory/export/download?token=def".to_string(),
            "Plan.zip".to_string()
        )]
    );
    state.queue_export_download(true, &status);
    assert!(state.take_downloads().is_empty());
}

#[test]
fn running_exports_are_polled_until_done() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.export_open = true;
    state.export_job = Some("job-1".into());
    assert!(state.poll_exports(10.0));
    assert!(state.export_busy);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::CheckExportStatus { job_id }) if job_id == "job-1"
    ));
    assert!(state.poll_exports(10.5));
    state.export_busy = false;
    assert!(state.poll_exports(10.5));
    assert!(state.poll_exports(11.0));

    state.export_open = false;
    state.trajectory_export_job = Some("job-2".into());
    state.trajectory_export_busy = false;
    state.trajectory_export_next_poll = 12.0;
    assert!(state.poll_exports(11.0));
    while actions.try_recv().is_ok() {}
    assert!(state.poll_exports(12.0));
    assert!(state.trajectory_export_busy);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::CheckTrajectoryExport { job_id }) if job_id == "job-2"
    ));
    state.trajectory_export_status = Some(TrajectoryExportStatus {
        job_id: "job-2".into(),
        state: "done".into(),
        phase: "done".into(),
        file_name: "out.zip".into(),
        download_url: None,
        size_bytes: None,
        counts: None,
        error: None,
    });
    assert!(!state.poll_exports(20.0));
}

#[test]
fn pasted_images_upload_as_composer_attachments() {
    use base64::Engine as _;

    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    let plain = rune::ClipboardContent::new("plain text");
    assert!(!state.paste_attachments(&plain));
    let png = base64::engine::general_purpose::STANDARD.decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
    )
    .expect("fixture png");
    let image = rune::ClipboardImage::from_png(png).expect("valid png fixture");
    let content = rune::ClipboardContent::new("")
        .with_image(image)
        .with_files(vec![std::path::PathBuf::from("/tmp/shot.PNG")]);
    assert!(state.paste_attachments(&content));
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    let action = loop {
        if let Ok(action) = actions.try_recv() {
            break action;
        }
        assert!(
            std::time::Instant::now() < deadline,
            "upload action arrived in time"
        );
        std::thread::sleep(std::time::Duration::from_millis(10));
    };
    match action {
        Action::UploadAttachment {
            name,
            content_b64,
            size,
        } => {
            assert_eq!(name, "pasted-image.png");
            assert_eq!(size, Some(70));
            assert!(!content_b64.is_empty());
        }
        _ => panic!("expected UploadAttachment"),
    }
    std::thread::sleep(std::time::Duration::from_millis(120));
    assert!(
        actions.try_recv().is_err(),
        "the raster file beside the pasted image is not uploaded twice"
    );
}

#[test]
fn raster_image_duplicates_are_recognized_for_paste_filtering() {
    assert!(is_raster_image_mime("image/png"));
    assert!(is_raster_image_mime(" IMAGE/JPEG "));
    assert!(!is_raster_image_mime("application/pdf"));
    assert!(is_raster_image_path(std::path::Path::new("/tmp/shot.PNG")));
    assert!(is_raster_image_path(std::path::Path::new("photo.webp")));
    assert!(!is_raster_image_path(std::path::Path::new("/tmp/notes.md")));
}

#[test]
fn the_desk_localizes_call_metadata_without_translating_the_transcript() {
    let context: SubagentContext = serde_json::from_value(serde_json::json!({
        "id": "call-4", "status": "run", "agent": "helper",
        "tokens": 23, "tokens_in": 17, "tokens_out": 6,
        "tool_calls": ["read_file"],
        "messages": [{"role": "user", "text": "Keep this text"}]
    }))
    .unwrap();
    crate::i18n::set_language("zh");
    let body = agent_context_body(&context);
    let status = crate::i18n::shared("gui.ws.agent_run").unwrap();
    let role = crate::i18n::shared("gui.find.role_user").unwrap();
    crate::i18n::set_language("en");
    assert!(body.starts_with(&status));
    assert!(body.contains(&role));
    assert!(!body.contains("Tools:") && !body.contains(" in / "));
    for value in ["23", "17", "6", "read_file", "Keep this text"] {
        assert!(body.contains(value));
    }
}

#[test]
fn an_agent_record_opens_a_desk_pane_once() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.subagents_open = true;
    state.open_subagent_record("agent-1");
    assert!(!state.subagents_open);
    assert!(state.desk_open);
    assert_eq!(state.desk_panes.len(), 1);
    let pane = &state.desk_panes[0];
    assert!(pane.kind == DeskPaneKind::Agent);
    assert_eq!(pane.path, "agent-1");
    assert!(pane.loading);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadDeskAgent { id, .. }) if id == "agent-1"
    ));
    state.open_subagent_record("agent-1");
    assert_eq!(state.desk_panes.len(), 1);
}

#[test]
fn the_saved_key_is_asked_for_on_a_press() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.reveal_provider_key("openrouter");
    assert!(state.provider_busy);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::RevealProviderKey { slug }) if slug == "openrouter"
    ));
}

#[test]
fn the_key_on_screen_belongs_to_the_provider_that_asked_for_it() {
    let mut state = online_state();
    state.apply(
        Update::ProviderKeyRevealed {
            slug: "openrouter".into(),
            api_key: Some("sk-saved".into()),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state
            .provider_key_shown
            .as_ref()
            .map(|(_, key)| key.as_str()),
        Some("sk-saved")
    );
    // The provider the reader left takes its key with it.
    state.select_provider("anthropic");
    assert!(state.provider_key_shown.is_none());
}

#[test]
fn a_provider_that_keeps_no_key_shows_nothing() {
    let mut state = online_state();
    state.apply(
        Update::ProviderKeyRevealed {
            slug: "openrouter".into(),
            api_key: None,
        },
        &mut Tx::default(),
    );
    assert!(state.provider_key_shown.is_none());
    assert_eq!(
        state.provider_status.as_deref(),
        Some("This provider keeps no key of its own.")
    );
}

#[test]
fn provider_model_and_base_actions_dispatch_for_the_selected_provider() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.provider = Some("openrouter".into());
    state.provider_model = TextEdit::new("google/gemini-2.5-pro");
    state.add_provider_model();
    assert!(state.provider_busy);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::AddProviderModel { slug, model })
            if slug == "openrouter" && model == "google/gemini-2.5-pro"
    ));
    state.provider_busy = false;
    state.remove_provider_model("google/gemini-2.5-pro");
    assert!(state.provider_busy);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::RemoveProviderModel { slug, model })
            if slug == "openrouter" && model == "google/gemini-2.5-pro"
    ));
    state.provider_busy = false;
    state.reset_provider_base();
    assert!(state.provider_busy);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::SetProviderBase { slug, base })
            if slug == "openrouter" && base.is_empty()
    ));
    state.provider_busy = false;
    state.provider_header_name = TextEdit::new("X-Title");
    state.provider_header_value = TextEdit::new("Raven");
    state.add_provider_header();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::SetProviderHeader { slug, name, value })
            if slug == "openrouter" && name == "X-Title" && value.as_deref() == Some("Raven")
    ));
    state.provider_busy = false;
    state.remove_provider_header("X-Title");
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::SetProviderHeader { slug, name, value })
            if slug == "openrouter" && name == "X-Title" && value.is_none()
    ));
    state.provider_busy = false;
    state.provider_protocol_model = TextEdit::new("gpt-5");
    state.set_provider_protocol("responses");
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::SetProviderProtocol { slug, model, protocol })
            if slug == "openrouter" && model == "gpt-5" && protocol == "responses"
    ));
    state.provider_busy = false;
    state.start_provider_oauth();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::OauthLogin { slug }) if slug == "openrouter"
    ));
    state.provider_busy = false;
    state.provider_overlay_model = TextEdit::new("gpt-5");
    state.provider_overlay_label = TextEdit::new("GPT-5");
    state.provider_overlay_description = TextEdit::new("Flagship model");
    state.provider_overlay_efforts = TextEdit::new("low, high");
    state.add_provider_overlay();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::SetProviderOverlay { slug, model, label, description, reasoning_efforts, clear })
            if slug == "openrouter"
                && model == "gpt-5"
                && label == "GPT-5"
                && description == "Flagship model"
                && reasoning_efforts == vec!["low".to_string(), "high".to_string()]
                && !clear
    ));
    state.provider_busy = false;
    state.clear_provider_overlay("gpt-5");
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::SetProviderOverlay { slug, model, clear, .. })
            if slug == "openrouter" && model == "gpt-5" && clear
    ));
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "providers": {
            "openrouter": {
                "modelOverlay": {
                    "gpt-5": {
                        "label": "GPT-5",
                        "description": "Flagship model",
                        "reasoningEfforts": ["low", "high"]
                    }
                }
            }
        }
    }))
    .unwrap();
    let overlays = state.provider_overlays("openrouter");
    assert_eq!(overlays.len(), 1);
    assert_eq!(overlays[0].model, "gpt-5");
    assert_eq!(overlays[0].label, "GPT-5");
    assert_eq!(overlays[0].description, "Flagship model");
    assert_eq!(
        overlays[0].reasoning_efforts,
        vec!["low".to_string(), "high".to_string()]
    );
}

#[test]
fn a_hidden_desk_palette_keeps_new_changes_unread_until_it_returns() {
    let mut state = online_state();
    state.toggle_desk();
    state.show_desk_tab("changes");
    state.record_change("/tmp/a.rs", "edit", 2, 1, None);
    assert_eq!(state.desk_tab_unseen("changes"), 0);
    state.desk_open_change("/tmp/a.rs");
    assert!(state.desk_open);
    assert!(!state.desk_palette_visible());
    assert!(state.desk_button_name().starts_with("Workspace"));
    state.record_change("/tmp/b.rs", "edit", 1, 0, None);
    assert_eq!(state.desk_tab_unseen("changes"), 1);
    state.toggle_desk();
    assert_eq!(state.desk_tab_unseen("changes"), 0);
    state.desk_open_change("/tmp/a.rs");
    assert_eq!(state.desk_panes.len(), 1);
    assert!(!state.desk_palette_visible());
    state.desk_close_pane(state.desk_panes[0].id);
    assert!(state.desk_palette_visible());
    state.desk_open_path("/tmp/c.md");
    state.toggle_desk();
    assert!(state.escape(&mut Tx::default()));
    assert!(state.desk_panes.is_empty());
    assert!(state.desk_palette_visible());
    assert!(state.escape(&mut Tx::default()));
    assert!(!state.desk_open);
}

#[test]
fn desk_unseen_badges_clear_when_the_tab_or_item_is_seen() {
    let mut state = online_state();
    state.record_change("/tmp/a.rs", "edit", 2, 1, None);
    assert_eq!(state.desk_tab_unseen("changes"), 1);
    state.desk_open = true;
    state.desk_tab = "changes".into();
    state.mark_desk_tab_seen("changes");
    assert_eq!(state.desk_tab_unseen("changes"), 0);
    state.desk_open = false;
    state.record_change("/tmp/b.rs", "edit", 1, 0, None);
    assert_eq!(state.desk_tab_unseen("changes"), 1);
    state.desk_open = true;
    state.desk_tab = "deliverables".into();
    state.desk_open = false;
    state.desk_unseen_deliverables.push("/tmp/out.md".into());
    assert_eq!(state.desk_unseen_total(), 2);
    state.toggle_desk();
    assert_eq!(state.desk_tab_unseen("deliverables"), 0);
    let file: Deliverable = serde_json::from_value(serde_json::json!({
        "path": "/tmp/out.md",
        "name": "out.md",
        "title": "Out",
        "size": 12
    }))
    .unwrap();
    state.desk_open = false;
    state.desk_tab = "tasks".into();
    state.desk_deliverables = Some(vec![file]);
    state.mark_desk_tab_seen("deliverables");
    assert!(
        !state
            .desk_unseen_deliverables
            .iter()
            .any(|path| path == "/tmp/out.md")
    );
}

#[test]
fn browser_stage_points_map_through_the_fitted_frame() {
    assert_eq!(
        browser_stage_point(200.0, 100.0, 1000.0, 340.0),
        Some((200.0, 100.0))
    );
    assert_eq!(
        browser_stage_point(312.0, 100.0, 1224.0, 340.0),
        Some((200.0, 100.0))
    );
    assert_eq!(browser_stage_point(10.0, 100.0, 1224.0, 340.0), None);
    assert_eq!(
        browser_stage_point(500.0, 170.0, 500.0, 170.0),
        Some((1000.0 - 0.01, 340.0 - 0.01))
    );
    assert_eq!(browser_stage_point(1.0, 1.0, 0.0, 340.0), None);
}

#[test]
fn browser_watch_is_leased_while_a_started_page_shows() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.browser_open = true;
    state.browser = Some(
        serde_json::from_value(serde_json::json!({
            "ok": true,
            "started": true,
            "headful": false,
            "url": "https://example.test/"
        }))
        .unwrap(),
    );
    assert!(state.poll_browser_watch(0.0));
    assert!(state.browser_watch_busy);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::BrowserWatch {
            on: true,
            width: 1000,
            height: 340
        })
    ));
    state.browser_watch_busy = false;
    state.browser_watching = true;
    state.browser_watch_next = 10.0;
    assert!(state.poll_browser_watch(5.0));
    assert!(actions.try_recv().is_err());
    assert!(state.poll_browser_watch(10.0));
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::BrowserWatch { on: true, .. })
    ));
    state.browser_watch_busy = false;
    state.browser_watching = true;
    state.browser.as_mut().unwrap().headful = Some(true);
    assert!(state.poll_browser_watch(11.0));
    assert!(!state.browser_watching);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::BrowserWatch { on: false, .. })
    ));
}

#[test]
fn browser_address_routes_urls_and_searches() {
    for value in [
        "https://example.test/a?b=1",
        "example.com",
        "localhost:3000/docs",
        "localhost",
        "127.0.0.1:8080",
        "docs.rs/rope",
    ] {
        assert!(browser_urlish(value), "{value} names a page");
    }
    for value in ["rust lang", "hello", "a b.com", "just words here"] {
        assert!(!browser_urlish(value), "{value} is a search");
    }
    let mut state = State::default();
    state.language = "en".into();
    state.browser_url = TextEdit::new("rust async");
    assert_eq!(
        state.browser_submit_target().as_deref(),
        Some("https://duckduckgo.com/?q=rust%20async")
    );
    state.language = "zh".into();
    state.browser_url = TextEdit::new("a&b");
    assert_eq!(
        state.browser_submit_target().as_deref(),
        Some("https://www.baidu.com/s?wd=a%26b")
    );
    state.browser_url = TextEdit::new("https://raven.evermind.ai/docs");
    assert_eq!(
        state.browser_submit_target().as_deref(),
        Some("https://raven.evermind.ai/docs")
    );
    state.browser_url = TextEdit::new("   ");
    assert!(state.browser_submit_target().is_none());
}

#[test]
fn browser_updates_leave_a_focused_address_alone() {
    let mut state = online_state();
    state.browser_url = TextEdit::new("draft");
    state.browser_url_focused = true;
    state.apply(
        Update::Browser {
            state: serde_json::from_value(serde_json::json!({
                "ok": true,
                "started": true,
                "url": "https://example.test/"
            }))
            .unwrap(),
            tabs: None,
            frame: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.browser_url.text, "draft");
    state.browser_addr_focus(false);
    assert_eq!(state.browser_url.text, "https://example.test/");
    state.apply(
        Update::Browser {
            state: serde_json::from_value(serde_json::json!({
                "ok": false,
                "available": true,
                "error": "net::ERR_FAILED"
            }))
            .unwrap(),
            tabs: None,
            frame: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.browser_error.as_deref(), Some("net::ERR_FAILED"));
    state.apply(Update::BrowserAbsent, &mut Tx::default());
    assert!(state.browser_absent);
    assert!(state.browser.is_none());
}

#[test]
fn desk_panes_move_resize_and_clamp_inside_the_desk() {
    let mut state = State::default();
    let id = state.desk_push(DeskPane {
        id: 1,
        kind: DeskPaneKind::File,
        title: "notes.md".into(),
        path: "/tmp/notes.md".into(),
        body: "hello".into(),
        agent: String::new(),
        handle: String::new(),
        loading: false,
        added: 0,
        deleted: 0,
        x: 0.0,
        y: 0.0,
        w: 624.0,
        h: 330.0,
    });
    let pane = state.desk_panes.iter().find(|pane| pane.id == id).unwrap();
    assert_eq!((pane.x, pane.y, pane.w, pane.h), (8.0, 8.0, 624.0, 330.0));
    state.desk_move_pane(1, [8.0, 8.0, 624.0, 330.0], 100.0, 60.0);
    let pane = state.desk_panes.iter().find(|pane| pane.id == 1).unwrap();
    assert_eq!((pane.x, pane.y), (16.0, 68.0));
    state.desk_resize_pane(1, [16.0, 68.0, 624.0, 330.0], -500.0, 500.0);
    let pane = state.desk_panes.iter().find(|pane| pane.id == 1).unwrap();
    assert_eq!((pane.w, pane.h), (280.0, 632.0));
    let geometry = DeskGeometry {
        x: 200.0,
        y: 120.0,
        w: DESK_DEFAULT_WIDTH,
        h: DESK_DEFAULT_HEIGHT,
        detached: true,
        fill: true,
    };
    state.desk_begin_palette_drag(geometry);
    state.desk_move_palette(-300.0, -100.0, [1000.0, 800.0], 600.0, 38.0);
    assert_eq!((state.desk_palette_x, state.desk_palette_y), (8.0, 20.0));
    state.desk_move_palette(2000.0, 2000.0, [1000.0, 800.0], 600.0, 38.0);
    assert_eq!(
        (state.desk_palette_x, state.desk_palette_y),
        (1000.0 - DESK_DEFAULT_WIDTH - DESK_VIEWPORT_GUTTER, 260.0)
    );
    // Letting go near the anchor snaps the desk back under the header.
    let anchored = desk_display_geometry(
        DeskGeometry {
            detached: false,
            ..geometry
        },
        [1000.0, 800.0],
        600.0,
        38.0,
    );
    state.desk_begin_palette_drag(DeskGeometry {
        x: anchored.x - 10.0,
        y: anchored.y + 8.0,
        ..anchored
    });
    state.desk_finish_palette_drag([1000.0, 800.0], 600.0, 38.0);
    assert!(!state.desk_palette_detached);
    assert_eq!(
        (state.desk_palette_x, state.desk_palette_y),
        (anchored.x, anchored.y)
    );
    let shown = desk_display_geometry(state.desk_geometry(), [1000.0, 800.0], 600.0, 38.0);
    assert_eq!(shown.h, 600.0 - 38.0 - DESK_ANCHOR_GAP);
}

#[test]
fn desk_resize_grows_left_when_anchored_and_releases_fill_when_pulled() {
    let window = [1000.0, 800.0];
    let (limit, topbar) = (600.0, 38.0);
    let mut state = State::default();
    let anchored = desk_display_geometry(DeskGeometry::default(), window, limit, topbar);
    assert_eq!(anchored.x, 1000.0 - DESK_LAUNCHER_EDGE - DESK_DEFAULT_WIDTH);
    assert_eq!(anchored.y, topbar + DESK_ANCHOR_GAP);
    assert_eq!(anchored.h, limit - topbar - DESK_ANCHOR_GAP);
    state.desk_begin_palette_resize(anchored);
    state.desk_resize_palette(-60.0, 0.0, window, limit, topbar);
    let wider = state.desk_geometry();
    assert_eq!(wider.w, 360.0);
    assert_eq!(wider.x, 1000.0 - DESK_LAUNCHER_EDGE - 360.0);
    assert!(state.desk_palette_fill);
    state.desk_finish_palette_resize(window, limit, topbar);
    assert!(state.desk_palette_fill);
    state.desk_begin_palette_resize(wider);
    state.desk_resize_palette(0.0, -80.0, window, limit, topbar);
    state.desk_finish_palette_resize(window, limit, topbar);
    assert!(!state.desk_palette_fill);
    assert_eq!(state.desk_palette_h, 470.0);
    state.desk_begin_palette_resize(DeskGeometry {
        x: 200.0,
        y: 100.0,
        w: 300.0,
        h: 300.0,
        detached: true,
        fill: false,
    });
    state.desk_resize_palette(40.0, 30.0, window, limit, topbar);
    assert_eq!(
        (
            state.desk_palette_x,
            state.desk_palette_y,
            state.desk_palette_w,
            state.desk_palette_h
        ),
        (200.0, 100.0, 340.0, 330.0)
    );
    state.desk_finish_palette_resize(window, limit, topbar);
}

#[test]
fn desk_geometry_round_trips_through_prefs() {
    let mut prefs = rune::prefs::Prefs::memory();
    let geometry = DeskGeometry {
        x: 123.0,
        y: 45.0,
        w: 360.0,
        h: 410.0,
        detached: true,
        fill: false,
    };
    prefs
        .set(
            PREFS_DESK_GEOMETRY,
            &serde_json::to_string(&geometry).unwrap(),
        )
        .expect("write geometry");
    let mut state = State::default();
    state.adopt_prefs(prefs);
    assert_eq!(state.desk_geometry(), geometry);
}

#[test]
fn escape_answers_the_credential_and_approval_cards_without_stopping_the_turn() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    let mut tx = Tx::default();
    state.credential = Some(CredentialRequest {
        request_id: "cred-1".into(),
        conversation_id: "s1".into(),
        label: "API key".into(),
        note: String::new(),
        replaces: false,
    });
    assert!(state.escape(&mut tx));
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::SkipCredential { request_id, .. }) if request_id == "cred-1"
    ));
    assert!(state.running && state.turn.is_some());
    state.ask_busy = false;
    state.credential = None;
    state.approvals.insert(
        "ap-1".into(),
        Approval {
            approval_id: "ap-1".into(),
            conversation_id: Some("s1".into()),
            command: "git status".into(),
            description: "A read of the working tree.".into(),
            kind: "shell.exec".into(),
            family: String::new(),
            suggested_pattern: String::new(),
            origin: None,
            evidence: Value::Null,
        },
    );
    assert!(state.escape(&mut tx));
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::Respond {
            decision: Decision::Deny,
            ..
        })
    ));
    assert!(state.running && state.turn.is_some());
}

#[test]
fn escape_takes_back_the_topmost_layer_in_order() {
    let mut state = online_state();
    let mut tx = Tx::default();
    state.find_open = true;
    state.settings_open = true;
    assert!(state.escape(&mut tx));
    assert!(!state.find_open);
    assert!(state.settings_open);
    state.rail_more_open = true;
    assert!(state.escape(&mut tx));
    assert!(!state.settings_open);
    assert!(state.rail_more_open);
    assert!(state.escape(&mut tx));
    assert!(!state.rail_more_open);
    state.permission_menu_open = true;
    state.plus_menu_open = true;
    state.knowledge_menu_open = true;
    assert!(state.escape(&mut tx));
    assert!(!state.permission_menu_open);
    assert!(state.plus_menu_open);
    assert!(state.escape(&mut tx));
    assert!(!state.plus_menu_open);
    assert!(state.escape(&mut tx));
    assert!(!state.knowledge_menu_open);
    state.desk_open = true;
    state.desk_panes.push(DeskPane {
        id: 1,
        kind: DeskPaneKind::File,
        title: "notes.md".into(),
        path: "/tmp/notes.md".into(),
        body: String::new(),
        agent: String::new(),
        handle: String::new(),
        loading: false,
        added: 0,
        deleted: 0,
        x: 0.0,
        y: 0.0,
        w: 320.0,
        h: 240.0,
    });
    state.desk_toggle_solo(1);
    assert!(state.escape(&mut tx));
    assert_eq!(state.desk_solo, None);
    assert_eq!(state.desk_panes.len(), 1);
    assert!(state.escape(&mut tx));
    assert!(state.desk_panes.is_empty());
    assert!(state.desk_open);
    assert!(state.escape(&mut tx));
    assert!(!state.desk_open);
    state.running = false;
    state.turn = None;
    assert!(!state.escape(&mut tx));
    state.running = true;
    state.turn = Some("turn-1".into());
    assert!(state.escape(&mut tx));
}

#[test]
fn rail_width_and_folded_groups_are_remembered() {
    let mut prefs = rune::prefs::Prefs::memory();
    prefs.set(PREFS_RAIL_WIDTH, &333.0f32).expect("width");
    prefs
        .set(
            PREFS_RAIL_FOLDED,
            &serde_json::to_string(&vec!["recent".to_owned()]).expect("encode"),
        )
        .expect("folded");
    let mut state = State::default();
    state.adopt_prefs(prefs);
    assert_eq!(state.rail_width, 333.0);
    assert!(state.rail_group_folded("recent"));
    state.resize_rail(333.0, 40.0);
    state.finish_rail_drag();
    assert_eq!(
        state
            .prefs
            .as_ref()
            .and_then(|prefs| prefs.get::<f32>(PREFS_RAIL_WIDTH)),
        Some(373.0)
    );
    state.toggle_rail_group("imported");
    let stored = state
        .prefs
        .as_ref()
        .and_then(|prefs| prefs.get::<String>(PREFS_RAIL_FOLDED))
        .expect("folded groups stored");
    let groups: Vec<String> = serde_json::from_str(&stored).expect("decode");
    assert!(groups.contains(&"recent".to_owned()));
    assert!(groups.contains(&"imported".to_owned()));
}

#[test]
fn ime_composition_keeps_enter_and_arrows_out_of_app_shortcuts() {
    use rune::Ime;
    let mut state = online_state();
    let mut tx = Tx::default();
    state.search = TextEdit::new("re");
    state.search.ime(&Ime::Preedit("re".into(), None, vec![]));
    let enter = KeyEvent {
        key: Key::Enter,
        mods: rune::Mods::default(),
    };
    assert!(!state.search_key(&enter, &mut tx));
    assert!(!state.find_open);
    let down = KeyEvent {
        key: Key::Down,
        mods: rune::Mods::default(),
    };
    assert!(!state.search_key(&down, &mut tx));
    state.composer = TextEdit::new("ni");
    state.composer.ime(&Ime::Preedit("ni".into(), None, vec![]));
    let up = KeyEvent {
        key: Key::Up,
        mods: rune::Mods::default(),
    };
    assert!(!state.composer_key(&up));
}

#[test]
fn role_values_read_chat_title_media_and_everos_sections() {
    let mut state = State::default();
    state.models = Some(
        serde_json::from_value(serde_json::json!({
            "model": "claude-sonnet-4-5",
            "provider": "anthropic",
            "providers": []
        }))
        .unwrap(),
    );
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "sessionTitle": {"model": "claude-sonnet-4-5", "provider": "anthropic"},
        "tools": {
            "disabledTools": ["image_generate"],
            "media": {"image": {"model": "gpt-image-1", "quality": "high", "provider": ""}}
        }
    }))
    .unwrap();
    state.everos_roles = Some(
        serde_json::from_value(serde_json::json!({
            "available": true,
            "owned": true,
            "sections": {
                "llm": {"model": "mem-model", "provider": "anthropic"},
                "embedding": {"model": "embed-model", "provider": "openrouter"},
                "rerank": {"model": "rerank-model", "provider": "openrouter", "follows_main": false}
            },
            "required": ["embedding"],
            "supports": {"openrouter": ["rerank"]}
        }))
        .unwrap(),
    );
    let chat = role_value(&state, "chat").unwrap();
    assert_eq!(chat.model, "claude-sonnet-4-5");
    assert_eq!(chat.provider, "anthropic");
    let title = role_value(&state, "title").unwrap();
    assert_eq!(title.provider, "anthropic");
    let image = role_value(&state, "image").unwrap();
    assert_eq!(
        (image.model.as_str(), image.provider.as_str()),
        ("gpt-image-1", "openrouter")
    );
    assert!(role_value(&state, "video").is_none());
    let mem = role_value(&state, "memllm").unwrap();
    assert_eq!(
        (mem.model.as_str(), mem.provider.as_str()),
        ("mem-model", "anthropic")
    );
    assert!(role_value(&state, "multimodal").is_none());
    assert!(!role_clearable(&state, "chat"));
    assert!(role_clearable(&state, "title"));
    assert!(!role_clearable(&state, "embedding"));
    assert!(role_clearable(&state, "memllm"));
    assert!(role_optional("image"));
    assert!(!role_optional("chat"));
}

#[test]
fn role_providers_filter_by_media_and_rerank_support() {
    let mut state = State::default();
    state.models = Some(
        serde_json::from_value(serde_json::json!({
            "model": "m",
            "provider": "anthropic",
            "providers": [
                {"slug": "anthropic", "name": "Anthropic", "authenticated": true, "auth_type": "key"},
                {"slug": "openrouter", "name": "OpenRouter", "authenticated": true,
                 "auth_type": "key", "image_api": true, "video_api": true},
                {"slug": "ollama", "name": "Ollama", "authenticated": true, "auth_type": "local"},
                {"slug": "deepseek", "name": "DeepSeek", "authenticated": false, "auth_type": "key"}
            ]
        }))
        .unwrap(),
    );
    state.everos_roles = Some(
        serde_json::from_value(serde_json::json!({
            "available": true,
            "owned": true,
            "sections": {"rerank": {"model": "r", "provider": "openrouter"}},
            "supports": {"openrouter": ["rerank"], "ollama": ["rerank"]}
        }))
        .unwrap(),
    );
    let image: Vec<&str> = role_providers(&state, "image")
        .iter()
        .map(|p| p.slug.as_str())
        .collect();
    assert_eq!(image, vec!["openrouter"]);
    let video: Vec<&str> = role_providers(&state, "video")
        .iter()
        .map(|p| p.slug.as_str())
        .collect();
    assert_eq!(video, vec!["openrouter"]);
    let speech: Vec<&str> = role_providers(&state, "speech")
        .iter()
        .map(|p| p.slug.as_str())
        .collect();
    assert_eq!(speech, vec!["openrouter"]);
    let rerank: Vec<&str> = role_providers(&state, "rerank")
        .iter()
        .map(|p| p.slug.as_str())
        .collect();
    assert_eq!(rerank, vec!["openrouter"]);
    let title: Vec<&str> = role_providers(&state, "title")
        .iter()
        .map(|p| p.slug.as_str())
        .collect();
    assert_eq!(title, vec!["anthropic", "openrouter", "ollama"]);
    state
        .everos_roles
        .as_mut()
        .unwrap()
        .sections
        .get_mut("rerank")
        .unwrap()
        .provider = "ollama".into();
    let rerank: Vec<&str> = role_providers(&state, "rerank")
        .iter()
        .map(|p| p.slug.as_str())
        .collect();
    assert_eq!(rerank, vec!["openrouter", "ollama"]);
    state.everos_roles.as_mut().unwrap().available = false;
    assert!(role_providers(&state, "rerank").is_empty());
    assert!(!role_everos_missing(&state, "rerank"));
    state
        .everos_roles
        .as_mut()
        .unwrap()
        .sections
        .get_mut("rerank")
        .unwrap()
        .model
        .clear();
    assert!(role_everos_missing(&state, "rerank"));
}

#[test]
fn role_offered_models_narrow_by_kind_and_pin_current() {
    let provider: ProviderModels = serde_json::from_value(serde_json::json!({
        "slug": "openrouter",
        "name": "OpenRouter",
        "configured_models": ["claude-sonnet", "bge-embed", "bge-rerank", "flux-image"],
        "models": ["shortlist-chat"],
        "model_labels": {
            "claude-sonnet": {"kind": "text"},
            "bge-embed": {"kind": "embedding"},
            "bge-rerank": {"kind": "reranker"},
            "flux-image": {"kind": "image"}
        }
    }))
    .unwrap();
    assert_eq!(
        role_offered_models(&provider, "text", None),
        vec!["claude-sonnet"]
    );
    assert_eq!(
        role_offered_models(&provider, "embedding", None),
        vec!["bge-embed"]
    );
    assert_eq!(
        role_offered_models(&provider, "reranker", Some("custom-rerank")),
        vec!["custom-rerank", "bge-rerank"]
    );
    assert_eq!(
        role_offered_models(&provider, "reranker", Some("bge-rerank")),
        vec!["bge-rerank"]
    );
    let empty: ProviderModels = serde_json::from_value(serde_json::json!({
        "slug": "anthropic",
        "name": "Anthropic",
        "models": ["claude-short", "claude-haiku"],
        "model_labels": {"claude-short": {"kind": "text"}, "claude-haiku": {"kind": "text"}}
    }))
    .unwrap();
    assert_eq!(
        role_offered_models(&empty, "text", None),
        vec!["claude-short", "claude-haiku"]
    );
    assert!(role_offered_models(&empty, "embedding", None).is_empty());
}

#[test]
fn media_selection_keeps_quality_and_maps_openrouter_provider() {
    let raw: Map<String, Value> = serde_json::from_value(serde_json::json!({
        "tools": {
            "disabledTools": ["video_generate"],
            "media": {
                "image": {"model": "old", "quality": "high"},
                "speech": {"model": "old", "quality": "medium"}
            }
        }
    }))
    .unwrap();
    let open: Value = media_selection(&raw, "image", "flux", Some("openrouter"));
    assert_eq!(open["model"], "flux");
    assert_eq!(open["quality"], "high");
    assert_eq!(open["provider"], "");
    let custom: Value = media_selection(&raw, "image", "flux", Some("custom"));
    assert_eq!(custom["provider"], "custom");
    let clear: Value = media_selection(&raw, "image", "", None);
    assert_eq!(clear["model"], "");
    assert!(clear.get("provider").is_none());
    let speech: Value = media_selection(&raw, "speech", "tts", Some("openrouter"));
    assert_eq!(speech["model"], "tts");
    assert_eq!(speech["quality"], "medium");
    assert!(speech.get("provider").is_none());
    assert_eq!(disabled_tools(&raw), vec!["video_generate"]);
}

#[test]
fn chat_parameters_read_aliases_and_unbounded_caps() {
    let mut state = State::default();
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {
            "defaults": {
                "reasoningEffort": "high",
                "max_tool_iterations": 40,
                "context_window_tokens": 32000
            }
        }
    }))
    .unwrap();
    assert_eq!(chat_effort(&state), "high");
    assert_eq!(chat_iter_cap(&state), (false, 40));
    assert_eq!(chat_context_pin(&state), Some(32000));
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"maxToolIterations": 0}}
    }))
    .unwrap();
    assert_eq!(chat_iter_cap(&state), (true, 40));
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"maxToolIterations": null}}
    }))
    .unwrap();
    assert_eq!(chat_iter_cap(&state), (true, 40));
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "agents": {"defaults": {"maxToolIterations": 120}}
    }))
    .unwrap();
    assert_eq!(chat_iter_cap(&state), (false, 120));
}

#[test]
fn role_picker_dispatch_sets_media_and_clears_tool() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.models = Some(
        serde_json::from_value(serde_json::json!({
            "model": "m",
            "provider": "p",
            "providers": []
        }))
        .unwrap(),
    );
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "tools": {
            "disabledTools": ["image_generate", "video_generate"],
            "media": {"image": {"model": "old", "quality": "low"}}
        }
    }))
    .unwrap();
    state.open_role_picker("image");
    state.pick_role("flux", "openrouter", false);
    assert!(state.roles_busy);
    match actions.try_recv().unwrap() {
        Action::SetRole {
            role,
            model,
            provider,
            kind,
            typed,
            media_value,
            disabled_tools,
        } => {
            assert_eq!(role, "image");
            assert_eq!(
                (model.as_str(), provider.as_str(), kind.as_str()),
                ("flux", "openrouter", "image")
            );
            assert!(!typed);
            let value = media_value.unwrap();
            assert_eq!(value["provider"], "");
            assert_eq!(value["quality"], "low");
            assert_eq!(disabled_tools.unwrap(), vec!["video_generate"]);
        }
        _ => panic!("expected SetRole"),
    }
    state.roles_busy = false;
    state.role_picker = Some("image".into());
    state.role_picker = None;
    state.settings_raw = serde_json::from_value(serde_json::json!({
        "tools": {
            "disabledTools": ["video_generate"],
            "media": {"image": {"model": "flux", "quality": "high"}}
        }
    }))
    .unwrap();
    state.clear_role("image");
    match actions.try_recv().unwrap() {
        Action::ClearRole {
            role,
            media_value,
            disabled_tools,
        } => {
            assert_eq!(role, "image");
            assert_eq!(media_value.unwrap()["model"], "");
            assert_eq!(
                disabled_tools.unwrap(),
                vec!["video_generate", "image_generate"]
            );
        }
        _ => panic!("expected ClearRole"),
    }
}

#[test]
fn the_onboarding_language_menu_opens_and_closes_with_the_page() {
    let mut state = online_state();
    assert!(!state.onboard_lang_open);
    state.toggle_onboard_lang();
    assert!(state.onboard_lang_open);
    state.toggle_onboard_lang();
    assert!(!state.onboard_lang_open);
    state.toggle_onboard_lang();
    state.close_onboard();
    assert!(!state.onboard_lang_open);
}

#[test]
fn a_row_menu_opens_where_the_reader_pressed_and_closes_again() {
    let mut state = online_state();
    state.add(Role::Raven, "The answer.".into());
    let id = state.entries.last().expect("the answer").id;
    assert!(state.ctx_menu.is_none());
    state.open_ctx_menu(id, 120.0, 240.0);
    assert_eq!(state.ctx_menu, Some(id));
    assert_eq!(state.ctx_menu_point, Some((120.0, 240.0)));
    state.close_ctx_menu();
    assert!(state.ctx_menu.is_none());
    assert!(state.ctx_menu_point.is_none());
    state.close_ctx_menu();
    assert!(state.ctx_menu.is_none());
}

#[test]
fn export_turn_refresh_preserves_the_draft_and_lists_disappeared_refusals() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.open_export();
    let mut tx = Tx::default();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadExportTurns { .. })
    ));
    let listed = |rows| Update::ExportTurns {
        title: "Summary".into(),
        turns: serde_json::from_value(rows).unwrap(),
    };
    state.apply(
        listed(serde_json::json!([
            {"trace_id":"a","number":1,"input_preview":"First"},
            {"trace_id":"b","number":2},
            {"trace_id":"c","in_progress":true}
        ])),
        &mut tx,
    );
    assert_eq!(state.export_all_state(), "all");
    state.export_toggle_turn("c");
    assert_eq!(state.export_selected, ["a", "b"]);
    state.export_toggle_turn("b");
    assert_eq!(state.export_all_state(), "some");
    state.export_toggle_all();
    assert_eq!(state.export_all_state(), "all");
    state.export_next();
    state.export_file_name = TextEdit::new("draft.tar.gz");
    state.export_start();
    state.export_start();
    assert!(
        matches!(actions.try_recv(),Ok(Action::StartExport{file_name,trace_ids,..}) if file_name=="draft.tar.gz" && trace_ids==["a","b"])
    );
    state.apply(
        Update::ExportRefused(Box::new(ExportRefusal {
            fault: ExportFault::Changed,
            invalid: vec![("a".into(), "not_in_session".into())],
            flow_report: false,
        })),
        &mut tx,
    );
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadExportTurns { .. })
    ));
    state.apply(
        listed(serde_json::json!([{"trace_id":"b","number":2}])),
        &mut tx,
    );
    assert_eq!(state.export_step, "turns");
    assert_eq!(state.export_selected, ["b"]);
    assert_eq!(state.export_file_name.text, "draft.tar.gz");
    assert_eq!(state.export_refused[0].input_preview, "First");
    assert_eq!(state.export_fault, Some(ExportFault::Changed));
}

#[test]
fn export_single_turn_retries_lost_progress_and_ignores_late_results() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    let mut tx = Tx::default();
    state.open_export();
    state.apply(
        Update::ExportTurns {
            title: "Only".into(),
            turns: serde_json::from_value(serde_json::json!([{"trace_id":"only"}])).unwrap(),
        },
        &mut tx,
    );
    assert_eq!(state.export_step, "export");
    state.export_start();
    state.apply(
        Update::ExportJob {
            job_id: "job".into(),
        },
        &mut tx,
    );
    state.apply(Update::ExportJobLost("offline".into()), &mut tx);
    assert_eq!(state.export_job_lost.as_deref(), Some("offline"));
    state.dismiss_export();
    assert!(matches!(
        state.app_confirm.as_ref().map(|dialog| &dialog.action),
        Some(AppConfirmAction::CloseExport { flow }) if flow == "export"
    ));
    assert!(state.export_open);
    state.answer_app_confirm(false);
    assert!(state.app_confirm.is_none());
    assert!(state.export_open);
    state.export_requery();
    assert!(state.export_busy);
    let done =
        || {
            Update::ExportJobStatus(Box::new(serde_json::from_value(serde_json::json!({
        "job_id":"job","state":"done","file_name":"result.tar.gz","download_url":"/file",
        "counts":{"spans":2,"messages":1,"artifacts":0}
    })).unwrap()))
        };
    state.apply(done(), &mut tx);
    state.apply(done(), &mut tx);
    assert!(state.export_job_lost.is_none());
    assert_eq!(state.take_downloads().len(), 1);
    state.request_download("/file", "result.tar.gz");
    assert_eq!(state.take_downloads().len(), 1);
    state.dismiss_export();
    state.apply(done(), &mut tx);
    assert!(state.take_downloads().is_empty());
    assert!(!state.export_open);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadExportTurns { .. })
    ));
    assert!(matches!(actions.try_recv(), Ok(Action::StartExport { .. })));
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::CheckExportStatus { .. })
    ));
}

#[test]
fn export_decide_refusals_let_go_of_the_applying_state() {
    let mut state = online_state();
    state.export_acting = true;
    state.apply(
        Update::ReportConflict(vec!["item".into()]),
        &mut Tx::default(),
    );
    assert!(!state.export_acting);
    assert_eq!(state.export_fault, Some(ExportFault::Conflict));
    state.export_acting = true;
    state.apply(
        Update::ReportStateRefused {
            reason: "undecided".into(),
            item_ids: vec!["item".into()],
        },
        &mut Tx::default(),
    );
    assert!(!state.export_acting);
    assert_eq!(state.export_fault, Some(ExportFault::Undecided));
    state.export_acting = true;
    state.apply(Update::ReportFault("offline".into()), &mut Tx::default());
    assert!(!state.export_acting);
    state.export_acting = true;
    state.apply(Update::ReportRiskNeeded, &mut Tx::default());
    assert!(!state.export_acting);
}

#[test]
fn export_report_checks_the_receiver_acknowledgements_and_upload_risk() {
    let mut state = online_state();
    let (send, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(send);
    let mut tx = Tx::default();
    state.open_export_flow("report");
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadExportTurns { .. })
    ));
    assert!(matches!(actions.try_recv(), Ok(Action::ProbeBugReport)));
    state.apply(
        Update::ExportTurns {
            title: "Bug".into(),
            turns: serde_json::from_value(serde_json::json!([{"trace_id":"only"}])).unwrap(),
        },
        &mut tx,
    );
    state.apply(Update::BugProbeFailed(Some("offline".into())), &mut tx);
    state.export_description = TextEdit::new("Unexpected result");
    state.report_start();
    assert!(actions.try_recv().is_err());
    state.report_continue_anyway();
    assert!(matches!(actions.try_recv(), Ok(Action::StartReport { .. })));
    assert_eq!(state.export_pages(), ["problem", "decide", "upload"]);
    state.apply(
        Update::ReportStarted {
            report_id: "report".into(),
        },
        &mut tx,
    );
    let status = |v| Update::ReportStatus(Box::new(serde_json::from_value(v).unwrap()));
    state.apply(status(serde_json::json!({
        "report_id":"report","phase":"deciding",
        "items":[{"id":"one","kind":"suspected","linked":["two"]},{"id":"two","kind":"suspected"},{"id":"three","kind":"confirmed"}]
    })),&mut tx);
    assert_eq!(state.export_step, "decide");
    assert!(matches!(actions.try_recv(),Ok(Action::LoadReportItem{item_id,..}) if item_id=="one"));
    state.report_choose("redacted", true);
    state.report_decide();
    assert!(actions.try_recv().is_err());
    state.report_acknowledge("three", true);
    state.report_decide();
    assert!(
        matches!(actions.try_recv(),Ok(Action::DecideReport { decisions, acknowledged,.. }) if acknowledged==["three"] && decisions.len()==2 && decisions.iter().all(|d|d.action=="redacted"))
    );
    state.apply(
        status(serde_json::json!({
            "report_id":"report","phase":"ready","summary":{"classification":"needs_review"}
        })),
        &mut tx,
    );
    assert_eq!(state.export_step, "upload");
    state.report_upload();
    assert!(actions.try_recv().is_err());
    state.report_toggle_risk();
    state.report_upload();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::UploadReport {
            risk_accepted: true,
            ..
        })
    ));
    state.apply(
        status(serde_json::json!({
            "report_id":"report","phase":"upload_failed","error":{"retryable":true}
        })),
        &mut tx,
    );
    state.report_retry();
    assert!(matches!(actions.try_recv(), Ok(Action::RetryUpload { .. })));
}

#[test]
fn escape_clears_the_trajectory_pick_and_closes_details_only_inside_the_pane() {
    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    let mut tx = Tx::default();
    state.trajectory_open = true;
    state.trajectory_details_open = true;
    state.set_trajectory_pick(Some((10, 50)));
    tx.focused_path = Some(std::rc::Rc::from(
        "kit-root/trajectory-page/trajectory-island/trajectory-body/trajectory-details/trajectory-pin",
    ));
    assert!(state.escape(&mut tx));
    assert!(state.trajectory_picked.is_none());
    assert!(state.trajectory_details_open);
    assert!(actions.try_recv().is_err());

    tx.focused_path = Some(std::rc::Rc::from(
        "kit-root/trajectory-page/trajectory-island/trajectory-body/trajectory-waterfall",
    ));
    assert!(state.escape(&mut tx));
    assert!(state.trajectory_details_open);
    assert!(state.trajectory_open);
    assert!(matches!(actions.try_recv(), Ok(Action::Stop { .. })));

    let mut state = online_state();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.trajectory_open = true;
    state.trajectory_details_open = true;
    let mut tx = Tx::default();
    tx.focused_path = Some(std::rc::Rc::from(
        "kit-root/trajectory-page/trajectory-island/trajectory-body/trajectory-details/trajectory-tabs/trajectory-tab-overview",
    ));
    assert!(state.escape(&mut tx));
    assert!(!state.trajectory_details_open);
    assert!(state.trajectory_open);
    assert!(actions.try_recv().is_err());

    state.trajectory_details_open = true;
    state.running = false;
    state.turn = None;
    tx.focused_path = Some(std::rc::Rc::from(
        "kit-root/trajectory-page/trajectory-island/trajectory-body/trajectory-waterfall",
    ));
    assert!(!state.escape(&mut tx));
    assert!(state.trajectory_details_open);
    assert!(state.trajectory_open);

    state.trajectory_details_open = false;
    tx.focused_path = None;
    assert!(!state.escape(&mut tx));
    assert!(state.trajectory_open);
}

#[test]
fn escape_keeps_the_library_and_skill_shelf_behind_their_dialogs() {
    let mut state = online_state();
    let mut tx = Tx::default();
    state.knowledge_open = true;
    state.knowledge_settings_open = true;
    assert!(state.escape(&mut tx));
    assert!(!state.knowledge_settings_open);
    assert!(state.knowledge_open);
    assert!(state.escape(&mut tx));
    assert!(!state.knowledge_open);

    state.skills_open = true;
    state.open_hub_install("example", None);
    state.project_menu_open = true;
    state.picker_owner = Some(ProjectPickerOwner::Install);
    assert!(state.escape(&mut tx));
    assert!(state.picker_owner.is_none());
    assert_eq!(state.hub_install_id, "example");
    assert!(state.escape(&mut tx));
    assert!(state.hub_install_id.is_empty());
    assert!(state.skills_open);
    assert!(state.escape(&mut tx));
    assert!(!state.skills_open);
}

#[test]
fn escape_ignores_hidden_skill_controls_and_closes_a_connector_drawer_first() {
    let mut state = online_state();
    let mut tx = Tx::default();
    state.skills_open = true;
    state.hub_sort_open = true;
    state.open_trajectory();
    state.trajectory_details_open = false;
    state.running = false;
    state.turn = None;
    assert!(!state.escape(&mut tx));
    assert!(state.trajectory_open);
    state.close_trajectory();
    state.open_skills();
    assert!(!state.hub_sort_open);
    state.close_skills();
    state.extagents_open = true;
    state.machine_selected = Some("lab".into());
    assert!(state.escape(&mut tx));
    assert!(state.machine_selected.is_none());
    assert!(state.extagents_open);
    assert!(state.escape(&mut tx));
    assert!(!state.extagents_open);
}

#[test]
fn desk_magnet_applies_only_on_release_inside_both_34_point_bounds() {
    let window = [1200.0, 900.0];
    let start = desk_display_geometry(
        DeskGeometry {
            fill: false,
            ..Default::default()
        },
        window,
        800.0,
        43.0,
    );
    for (dx, dy, snaps) in [(-34.0, 34.0, true), (-34.1, 0.0, false), (0.0, 34.1, false)] {
        let mut state = State::default();
        state.desk_begin_palette_drag(start);
        state.desk_move_palette(dx, dy, window, 800.0, 43.0);
        assert!(state.desk_palette_detached);
        assert_eq!(state.desk_palette_x, start.x + dx);
        state.desk_finish_palette_drag(window, 800.0, 43.0);
        assert_eq!(state.desk_geometry() == start, snaps);
        assert_eq!(state.desk_palette_detached, !snaps);
    }
}

fn desk_pane_of(id: u64, kind: DeskPaneKind) -> DeskPane {
    DeskPane {
        id,
        kind,
        title: "pane".into(),
        path: "/tmp/pane".into(),
        body: String::new(),
        agent: String::new(),
        handle: String::new(),
        loading: false,
        added: 0,
        deleted: 0,
        x: 0.0,
        y: 0.0,
        w: 624.0,
        h: 330.0,
    }
}

#[test]
fn workspace_column_transitions_match_the_web_desk() {
    assert_eq!(ws_column_count(0, false), 0);
    assert_eq!(ws_column_count(2, false), 1);
    assert_eq!(ws_column_count(2, true), 2);
    assert_eq!(ws_column_count(3, false), 2);
    assert_eq!(
        ws_transition_width(520.0, 1, 2, 1200.0, 1630.0, None, None),
        1054.0
    );
    assert_eq!(
        ws_transition_width(720.0, 1, 2, 970.0, 1400.0, None, None),
        970.0
    );
    assert_eq!(
        ws_transition_width(0.0, 0, 1, 1200.0, 1630.0, None, Some(&DeskPaneKind::Task)),
        440.0
    );
    assert_eq!(
        ws_transition_width(0.0, 0, 1, 570.0, 1000.0, None, Some(&DeskPaneKind::File)),
        500.0
    );
    assert_eq!(
        ws_transition_width(
            0.0,
            0,
            1,
            1400.0,
            1830.0,
            Some(640.0),
            Some(&DeskPaneKind::File)
        ),
        640.0
    );
    assert_eq!(
        ws_transition_width(
            0.0,
            0,
            1,
            900.0,
            1830.0,
            Some(1300.0),
            Some(&DeskPaneKind::File)
        ),
        900.0
    );
    assert_eq!(
        ws_transition_width(0.0, 0, 1, 600.0, 600.0, None, Some(&DeskPaneKind::File)),
        320.0
    );

    let mut state = State::default();
    state.show_desk_panes();
    state.sync_workspace_layout(1830.0, 0.0);
    assert_eq!(state.ws_width, 420.0);
    let first = state.desk_push(desk_pane_of(1, DeskPaneKind::File));
    assert_eq!(state.ws_width, 915.0);
    state.desk_push(desk_pane_of(2, DeskPaneKind::File));
    assert_eq!(state.ws_width, 915.0);
    state.desk_drop_pane(first, 1, true);
    assert_eq!(state.ws_width, 1400.0);
    state.desk_close_pane(2);
    assert_eq!(state.ws_width, 693.0);
}

#[test]
fn workspace_width_remembers_drags_and_clamps_to_the_window() {
    assert_eq!(ws_pane_max(1060.0, 264.0), 366.0);
    assert_eq!(ws_pane_max(300.0, 0.0), 320.0);
    assert_eq!(ws_available_width(796.0, 1060.0), 366.0);
    assert_eq!(ws_available_width(636.0, 900.0), 636.0);

    let mut prefs = rune::prefs::Prefs::memory();
    prefs.set(PREFS_WS_WIDTH, &640.0f32).expect("ws width");
    let mut state = State::default();
    state.adopt_prefs(prefs);
    assert_eq!(state.ws_width, 640.0);
    assert_eq!(state.ws_remembered, Some(640.0));
    state.sync_workspace_layout(1830.0, 0.0);
    state.desk_push(desk_pane_of(1, DeskPaneKind::File));
    assert_eq!(state.ws_width, 640.0);

    let mut state = State::default();
    state.adopt_prefs(rune::prefs::Prefs::memory());
    state.sync_workspace_layout(1060.0, 264.0);
    assert_eq!(state.ws_width, 366.0);
    assert_eq!(state.resize_workspace(400.0, -60.0, 1400.0, 0.0), 460.0);
    assert_eq!(state.resize_workspace(400.0, 5000.0, 1400.0, 0.0), 320.0);
    assert_eq!(state.resize_workspace(900.0, -5000.0, 2000.0, 0.0), 1200.0);
    assert_eq!(state.resize_workspace(900.0, -5000.0, 1400.0, 0.0), 970.0);
    state.finish_workspace_resize();
    assert_eq!(state.ws_remembered, Some(970.0));
    assert_eq!(
        state
            .prefs
            .as_ref()
            .and_then(|prefs| prefs.get::<f32>(PREFS_WS_WIDTH)),
        Some(970.0)
    );
    assert_eq!(state.nudge_workspace(-10.0, 1400.0, 0.0), 960.0);
    assert_eq!(state.nudge_workspace(40.0, 2000.0, 0.0), 1000.0);
    assert_eq!(state.nudge_workspace(500.0, 1400.0, 0.0), 970.0);

    let mut state = State::default();
    state.sync_workspace_layout(1400.0, 0.0);
    assert_eq!(state.ws_width, 420.0);
    state.sync_workspace_layout(1600.0, 0.0);
    assert_eq!(state.ws_width, 420.0);
    state.resize_workspace(420.0, -280.0, 1600.0, 0.0);
    state.finish_workspace_resize();
    assert_eq!(state.ws_width, 700.0);
    state.sync_workspace_layout(700.0, 264.0);
    assert_eq!(state.ws_width, 320.0);
    state.sync_workspace_layout(1600.0, 264.0);
    assert_eq!(state.ws_width, 320.0);
}

#[test]
fn desk_escape_peels_fullscreen_picked_node_active_pane_and_desk() {
    let mut state = online_state();
    state.running = false;
    state.turn = None;
    let mut tx = Tx::default();
    state.desk_open = true;
    state.desk_palette_open = false;
    let task = state.desk_push(desk_pane_of(1, DeskPaneKind::Task));
    let other = state.desk_push(desk_pane_of(2, DeskPaneKind::File));
    assert_eq!(state.desk_active, Some(other));
    state.desk_set_active(task);
    assert_eq!(state.desk_active, Some(task));
    state.desk_pick_task_node(task, Some("n1"));
    state.desk_toggle_solo(task);
    assert_eq!(state.desk_solo, Some(task));

    assert!(state.escape(&mut tx));
    assert_eq!(state.desk_solo, None);
    assert_eq!(state.desk_panes.len(), 2);
    assert_eq!(
        state.desk_task_nodes.get(&task).map(String::as_str),
        Some("n1")
    );

    assert!(state.escape(&mut tx));
    assert!(!state.desk_task_nodes.contains_key(&task));
    assert_eq!(state.desk_panes.len(), 2);

    assert!(state.escape(&mut tx));
    assert_eq!(state.desk_panes.len(), 1);
    assert!(!state.desk_panes.iter().any(|pane| pane.id == task));
    assert_eq!(state.desk_active, Some(other));

    assert!(state.escape(&mut tx));
    assert!(state.desk_panes.is_empty());
    assert_eq!(state.desk_active, None);
    assert!(state.desk_open);
    assert!(state.desk_palette_visible());

    assert!(state.escape(&mut tx));
    assert!(!state.desk_open);
    assert!(!state.desk_palette_open);
}

#[test]
fn a_closed_desk_palette_leaves_escape_to_the_page() {
    let mut state = online_state();
    state.running = false;
    state.turn = None;
    state.desk_open = true;
    state.desk_palette_open = false;
    let mut tx = Tx::default();
    assert!(!state.escape(&mut tx));
    assert!(state.desk_open);
}

#[test]
fn deleting_sessions_archive_rows_and_schedules_uses_the_shared_sheet() {
    crate::i18n::set_language("en");
    let mut state = online_state();
    state.running = false;
    state.turn = None;
    state.sessions = vec![Session::new("s1".into(), "Plan")];
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);

    state.ask_row_delete("s1");
    let dialog = state.app_confirm.as_ref().expect("the session question");
    assert_eq!(dialog.title, "Delete session");
    assert_eq!(
        dialog.body,
        "\"Plan\" will be deleted from disk. There is no undo."
    );
    assert_eq!(dialog.label, "Delete");
    assert!(state.app_confirm_focus);
    state.answer_app_confirm(false);
    assert!(state.app_confirm.is_none());
    assert!(actions.try_recv().is_err());

    state.ask_row_delete("s1");
    assert!(state.escape(&mut Tx::default()));
    assert!(state.app_confirm.is_none());
    assert!(actions.try_recv().is_err());

    state.ask_row_delete("s1");
    state.answer_app_confirm(true);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::Delete { session }) if session == "s1"
    ));

    let mut archived = Session::new("arch-1".into(), "");
    archived.preview = "Preview name".into();
    state.archive = Some(vec![archived]);
    state.ask_delete_archive("arch-1");
    let dialog = state.app_confirm.as_ref().expect("the archive question");
    assert_eq!(dialog.title, "Delete Preview name?");
    assert_eq!(
        dialog.body,
        "The transcript is removed from disk. This cannot be undone."
    );
    assert_eq!(dialog.label, "Delete");
    state.answer_app_confirm(true);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::DeleteArchived { id }) if id == "arch-1"
    ));

    state.cron = Some(vec![CronJob {
        id: "digest".into(),
        name: "Daily digest".into(),
        enabled: true,
        kind: "cron".into(),
        expr: "0 9 * * *".into(),
        every_ms: None,
        at_ms: None,
        tz: String::new(),
        message: "Say hi".into(),
        next_run_at_ms: None,
        last_run_at_ms: None,
        last_status: None,
        last_error: None,
    }]);
    state.cron_selected = Some("digest".into());
    state.ask_delete_cron();
    let dialog = state.app_confirm.as_ref().expect("the schedule question");
    assert_eq!(dialog.title, "Delete schedule");
    assert_eq!(
        dialog.body,
        "After deleting \"Daily digest\" it stops triggering. Sessions it already produced are kept."
    );
    assert_eq!(dialog.label, "Delete");
    state.answer_app_confirm(true);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::DeleteCron { id }) if id == "digest"
    ));
}

#[test]
fn pinning_a_row_says_so_and_reverts_when_the_server_refuses() {
    crate::i18n::set_language("en");
    let mut state = online_state();
    state.turn = None;
    state.running = false;
    state.selected = None;
    state.sessions = vec![Session::new("s1".into(), "Plan")];
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);

    state.toggle_session_pin("s1");
    assert!(state.sessions[0].pinned);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Pinned")
    );
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::PinSession { session, pinned }) if session == "s1" && pinned
    ));
    state.apply(Update::Failed("denied".into()), &mut Tx::default());
    assert!(!state.sessions[0].pinned);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not save the pin - denied")
    );

    state.toggle_session_pin("s1");
    assert!(state.sessions[0].pinned);
    let _ = actions.try_recv();
    state.apply(
        Update::Pinned {
            session: "s1".into(),
            pinned: true,
        },
        &mut Tx::default(),
    );
    assert!(state.sessions[0].pinned);
    state.toggle_session_pin("s1");
    assert!(!state.sessions[0].pinned);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Unpinned")
    );
}

#[test]
fn renaming_another_row_opens_that_conversation_first() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.demo();
    let mut tx = Tx::default();
    state.row_menu_rename("demo:docs", &mut tx);
    assert_eq!(
        state.selected.as_ref().map(|session| session.id.as_str()),
        Some("demo:docs")
    );
    assert_eq!(state.renaming.as_deref(), Some("demo:docs"));
    assert_eq!(state.rename.text, "Outline the setup guide");
    assert!(state.rail_menu.is_none());

    state.cancel_rename();
    state.row_menu_rename("imported:notes", &mut tx);
    assert_eq!(state.rail_edit.as_deref(), Some("imported:notes"));
    assert_eq!(state.rail_edit_text.text, "Release notes pack");
    assert_eq!(
        state.selected.as_ref().map(|session| session.id.as_str()),
        Some("demo:docs")
    );
}

#[test]
fn a_live_thought_clocks_and_keeps_its_span_when_the_answer_starts() {
    let mut state = online_state();
    state.turn = Some("turn-1".into());
    state.running = true;
    state.clock_s = 10.0;
    state.event(TurnEvent::Thinking {
        text: "plan".into(),
    });
    let entry = state.entries.last().expect("the thought");
    assert!(entry.think_live);
    assert_eq!(entry.think_started, 10.0);

    state.clock_s = 15.0;
    state.event(TurnEvent::Thinking {
        text: " more".into(),
    });
    assert_eq!(state.entries.len(), 1);
    assert_eq!(state.entries[0].text, "plan more");

    state.event(TurnEvent::Token {
        text: "answer".into(),
        target: None,
    });
    let thought = &state.entries[0];
    assert!(!thought.think_live);
    assert_eq!(thought.think_ms, Some(5000));
    assert_eq!(state.entries.len(), 2);

    state.clock_s = 20.0;
    state.event(TurnEvent::Thinking {
        text: "again".into(),
    });
    state.clock_s = 22.0;
    state.finish_turn();
    let thought = state.entries.last().expect("the second thought");
    assert_eq!(thought.role, Role::Thinking);
    assert!(!thought.think_live);
    assert_eq!(thought.think_ms, Some(2000));
}

#[test]
fn an_update_check_says_up_to_date_and_failure() {
    let mut state = online_state();
    state.running = false;
    state.turn = None;
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.check_update();
    assert!(state.checking_update);
    assert!(matches!(actions.try_recv(), Ok(Action::CheckUpdate)));
    state.apply(
        Update::UpdateInfo {
            update_available: false,
            latest_version: None,
        },
        &mut Tx::default(),
    );
    assert!(!state.checking_update);
    assert_eq!(state.update_check_note, Some("latest"));
    assert!(state.update_check_note_until > 0.0);
    assert!(state.poll_clock(2.3));
    assert_eq!(state.update_check_note, None);

    state.check_update();
    assert!(matches!(actions.try_recv(), Ok(Action::CheckUpdate)));
    state.apply(Update::Failed("offline".into()), &mut Tx::default());
    assert!(!state.checking_update);
    assert_eq!(state.update_check_note, Some("failed"));
    assert!(state.poll_clock(5.0));
    assert_eq!(state.update_check_note, None);

    state.check_update();
    assert!(matches!(actions.try_recv(), Ok(Action::CheckUpdate)));
    state.apply(
        Update::UpdateInfo {
            update_available: true,
            latest_version: Some("2.0".into()),
        },
        &mut Tx::default(),
    );
    assert_eq!(state.latest_version.as_deref(), Some("2.0"));
    assert_eq!(state.update_check_note, None);
}

#[test]
fn a_deleted_session_is_said_in_the_catalogue_s_words() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.sessions.push(Session::new("s1".into(), "Plan"));
    state.sessions.push(Session::new("s2".into(), "Notes"));
    state.apply(
        Update::Deleted {
            session: "s1".into(),
            deleted: Some("s1".into()),
            still_on_disk: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("\"Plan\" deleted")
    );
    assert!(!state.sessions.iter().any(|session| session.id == "s1"));

    state.apply(
        Update::Deleted {
            session: "s2".into(),
            deleted: None,
            still_on_disk: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("\"Notes\" was already gone; removed from the list")
    );

    state.sessions.push(Session::new("s3".into(), "Kept"));
    state.apply(
        Update::Deleted {
            session: "s3".into(),
            deleted: None,
            still_on_disk: true,
        },
        &mut Tx::default(),
    );
    assert!(state.sessions.iter().any(|session| session.id == "s3"));
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not delete \"Kept\": The session file is still on disk")
    );
}

#[test]
fn session_write_refusals_name_the_session_or_the_reason() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.sessions.push(Session::new("s1".into(), "Plan"));
    state.selected = Some(Session::new("s1".into(), "Plan"));
    state.apply(Update::RenameFailed("too long".into()), &mut Tx::default());
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not save the name - too long")
    );
    state.apply(
        Update::PinFailed {
            session: "s1".into(),
            pinned: true,
            detail: "denied".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not save the pin - denied")
    );
    state.apply(Update::ArchiveFailed("busy".into()), &mut Tx::default());
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not archive the session - busy")
    );
    state.apply(Update::RestoreFailed("gone".into()), &mut Tx::default());
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not restore the session - gone")
    );
    state.apply(Update::BranchFailed("offline".into()), &mut Tx::default());
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not branch - offline")
    );
}

#[test]
fn branching_opens_the_fork_and_says_how_many_messages_it_carried() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.selected = Some(Session::new("s1".into(), "Plan"));
    state.apply(
        Update::Branched {
            child: None,
            title: None,
            messages: 0,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("This session has no content yet, so it cannot be branched")
    );
    state.apply(
        Update::Branched {
            child: Some("s2".into()),
            title: None,
            messages: 3,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Branched, carrying 3 messages")
    );
    let fork = state
        .sessions
        .iter()
        .find(|session| session.id == "s2")
        .expect("the fork is on the rail");
    assert_eq!(fork.title, "Branched session");
    assert_eq!(fork.preview, "Branched from the current session");
    assert_eq!(fork.message_count, 3);
}

#[test]
fn archiving_says_so_and_offers_the_way_back() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.sessions.push(Session::new("s1".into(), "Plan"));
    state.apply(
        Update::Archived {
            session: "s1".into(),
        },
        &mut Tx::default(),
    );
    let notice = state.notices.last().expect("the archive is said");
    assert_eq!(notice.text, "Archived Plan");
    assert_eq!(
        notice.action,
        Some(NoticeAction::RestoreArchived("s1".into()))
    );
    assert!(!state.sessions.iter().any(|session| session.id == "s1"));
}

#[test]
fn clearing_and_compacting_say_the_catalogue_words() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.sessions.push(Session::new("s1".into(), "Plan"));
    state.selected = Some(Session::new("s1".into(), "Plan"));
    state.apply(
        Update::Compressed {
            session: "s1".into(),
            removed: 5,
            before_tokens: 12345,
            after_tokens: 4000,
            noop: false,
            headline: String::new(),
            note: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.composer_status.as_deref(),
        Some("Archived 5 messages - 12.3k to 4.0k tokens")
    );
    state.apply(
        Update::Compressed {
            session: "s1".into(),
            removed: 0,
            before_tokens: 100,
            after_tokens: 100,
            noop: true,
            headline: String::new(),
            note: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.composer_status.as_deref(),
        Some("Nothing to compact yet")
    );
    state.apply(
        Update::CompressFailed {
            session: "s1".into(),
            detail: "busy".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.composer_status.as_deref(),
        Some("Compact failed: busy")
    );
    state.apply(
        Update::ClearFailed {
            session: "s1".into(),
            detail: "busy".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.composer_status.as_deref(),
        Some("Clear session: busy")
    );
    state.sessions.push(Session::new("s2".into(), "Other"));
    state.apply(
        Update::ClearFailed {
            session: "s2".into(),
            detail: "busy".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not clear \"Other\" - busy")
    );
    state.apply(
        Update::CompressFailed {
            session: "s2".into(),
            detail: "busy".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Could not compact \"Other\" - busy")
    );
}

#[test]
fn a_settings_write_that_failed_is_a_notice() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.archive_busy = true;
    state.archive_status = Some("Restoring session...".into());
    state.apply(Update::OperationFailed("denied".into()), &mut Tx::default());
    assert!(!state.archive_busy);
    assert!(state.archive_status.is_none());
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Operation failed: denied")
    );
    state.general_busy = true;
    state.cron_busy = true;
    state.apply(
        Update::ActionError {
            key: "gui.op.lang_failed",
            detail: "denied".into(),
        },
        &mut Tx::default(),
    );
    assert!(!state.general_busy);
    assert!(state.cron_busy);
    state.apply(
        Update::ActionError {
            key: "gui.op.action_failed",
            detail: "nope".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("That did not work - nope")
    );
    assert!(!state.cron_busy);
}

fn cron_job(id: &str, name: &str) -> crate::protocol::CronJob {
    crate::protocol::CronJob {
        id: id.into(),
        name: name.into(),
        enabled: true,
        kind: "cron".into(),
        expr: "0 9 * * *".into(),
        every_ms: None,
        at_ms: None,
        tz: String::new(),
        message: "say hi".into(),
        next_run_at_ms: None,
        last_run_at_ms: None,
        last_status: None,
        last_error: None,
    }
}

#[test]
fn cron_actions_say_the_catalogue_words() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.cron = Some(vec![cron_job("j1", "Morning")]);
    state.apply(
        Update::CronToggled {
            id: "j1".into(),
            enabled: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("\"Morning\" paused")
    );
    state.apply(
        Update::CronToggled {
            id: "j1".into(),
            enabled: true,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("\"Morning\" resumed")
    );
    state.apply(
        Update::CronTriggered { id: "j1".into() },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("\"Morning\" triggered - you will be told when it finishes")
    );
    state.cron_edit = Some(CronEdit {
        id: Some("j1".into()),
        freq: crate::cron::Freq::Day,
        every_ms: 3_600_000,
        wd: 1,
        dom: 1,
    });
    state.apply(Update::CronDeleted { id: "j1".into() }, &mut Tx::default());
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("\"Morning\" deleted")
    );
    assert!(state.cron_edit.is_none());
    assert!(state.cron_selected.is_none());

    state.apply(
        Update::CronSaved(crate::protocol::CronSaved {
            job: cron_job("j2", "Evening"),
            outcome: "created".into(),
        }),
        &mut Tx::default(),
    );
    let notice = state.notices.last().expect("the save is said");
    assert_eq!(notice.text, "\"Evening\" saved");
    assert_eq!(notice.action, Some(NoticeAction::RunCron("j2".into())));

    state.apply(
        Update::CronSaved(crate::protocol::CronSaved {
            job: cron_job("j2", "Evening"),
            outcome: "updated".into(),
        }),
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Saved")
    );

    state.apply(
        Update::CronSaved(crate::protocol::CronSaved {
            job: cron_job("j2", "Evening"),
            outcome: "skipped".into(),
        }),
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some(
            "No new job created - an existing one already carries this message; its schedule was kept"
        )
    );
}

#[test]
fn saving_a_schedule_refuses_the_fields_the_catalogue_names() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.cron_edit = Some(CronEdit {
        id: None,
        freq: crate::cron::Freq::Day,
        every_ms: 3_600_000,
        wd: 1,
        dom: 1,
    });
    state.cron_name = TextEdit::new("");
    state.cron_message = TextEdit::new("say hi");
    state.cron_at = TextEdit::new("09:00");
    state.cron_dom = TextEdit::new("1");
    state.save_cron();
    assert_eq!(state.cron_error.as_deref(), Some("Give it a name first"));

    state.cron_name = TextEdit::new("Morning");
    state.cron_message = TextEdit::new("");
    state.save_cron();
    assert_eq!(
        state.cron_error.as_deref(),
        Some("The instruction cannot be empty")
    );

    state.cron_message = TextEdit::new("say hi");
    state.cron_at = TextEdit::new("nope");
    state.save_cron();
    assert_eq!(
        state.cron_error.as_deref(),
        Some("Could not read that time format")
    );

    state.cron_at = TextEdit::new("09:00");
    if let Some(edit) = state.cron_edit.as_mut() {
        edit.freq = crate::cron::Freq::Month;
    }
    state.cron_dom = TextEdit::new("0");
    state.save_cron();
    assert_eq!(
        state.cron_error.as_deref(),
        Some("Pick a day of the month.")
    );
    state.cron_dom = TextEdit::new("15");
    state.save_cron();
    assert!(state.cron_error.is_none());
}

#[test]
fn a_refused_upgrade_names_the_reason_in_the_catalogue() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.upgrade_card = Some(UpgradeCard {
        text: "Upgrading Raven...".into(),
        progress: None,
        failure: None,
    });
    state.apply(
        Update::UpgradeFailed {
            reason: Some("editable".into()),
            detail: "source checkout".into(),
            command: None,
        },
        &mut Tx::default(),
    );
    let card = state.upgrade_card.as_ref().expect("the card stands");
    assert_eq!(card.text, "The upgrade did not finish");
    let failure = card.failure.as_ref().expect("the failure is on the card");
    assert_eq!(
        failure.detail,
        "This Raven is a source checkout, so released upgrades do not apply to it. Update it with git, then reinstall."
    );
    assert!(failure.command.is_none());
}

#[test]
fn an_upgrade_waits_on_a_running_turn_with_a_notice() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.apply(Update::UpgradeBusy, &mut Tx::default());
    assert!(state.upgrade_card.is_none());
    let notice = state.app_confirm.as_ref().expect("the notice sheet");
    assert_eq!(notice.tone, ConfirmTone::Notice);
    assert_eq!(notice.title, "Upgrade Raven?");
    assert_eq!(notice.label, "Close");
    assert_eq!(
        notice.body,
        "Raven is still working on a turn, a sub-agent or a question waiting for an answer, possibly in an IM channel. Upgrading restarts Raven and would cut that off, so let it finish first."
    );
    state.app_confirm = None;
    state.latest_version = Some("1.5".into());
    state.running = true;
    state.ask_upgrade();
    let notice = state.app_confirm.as_ref().expect("the notice sheet");
    assert_eq!(notice.tone, ConfirmTone::Notice);
    assert_eq!(
        notice.body,
        "A turn is still running. Let it finish before upgrading."
    );
}

#[test]
fn an_upgrade_with_no_answer_gives_up_after_twenty_minutes() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.upgrade_card = Some(UpgradeCard {
        text: "Upgrading Raven...".into(),
        progress: None,
        failure: None,
    });
    state.upgrade_started_at = Some(100.0);
    assert!(state.poll_clock(1300.5));
    let card = state.upgrade_card.as_ref().expect("the card stands");
    assert_eq!(card.text, "The upgrade did not finish");
    assert_eq!(
        card.failure.as_ref().map(|failure| failure.detail.as_str()),
        Some("It has been 20 minutes with no answer from Raven.")
    );
    assert!(!state.upgrade_busy);
}

#[test]
fn a_workspace_image_failure_only_affects_the_selected_picture() {
    let mut state = State::default();
    state.workspace_image = Some("b.png".into());
    state.workspace_busy = true;
    let failure = |path: &str| Update::WorkspaceImage {
        path: path.into(),
        image: None,
        error: crate::i18n::shared("gui.ws.file_gone"),
    };
    state.apply(failure("a.png"), &mut Tx::default());
    assert!(state.workspace_busy);
    assert!(state.workspace_read_error.is_none());
    state.apply(failure("b.png"), &mut Tx::default());
    assert!(!state.workspace_busy);
    assert_eq!(
        state.workspace_read_error,
        crate::i18n::shared("gui.ws.file_gone")
    );
}

#[test]
fn a_workspace_file_that_failed_says_why() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.workspace_read_id = 4;
    state.workspace_busy = true;
    state.apply(
        Update::WorkspaceFileFailed {
            request: 4,
            message: "That file is no longer there.".into(),
        },
        &mut Tx::default(),
    );
    assert!(!state.workspace_busy);
    assert_eq!(
        state.workspace_read_error.as_deref(),
        Some("That file is no longer there.")
    );
    state.show_workspace_text("/work/big.log".into(), "x".into(), true);
    assert_eq!(
        state.workspace_status.as_deref(),
        Some("Too large to render here.")
    );
}

#[test]
fn a_workdir_browser_without_a_gateway_says_so() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.open_workdir_browser();
    assert_eq!(state.picker_owner, Some(ProjectPickerOwner::Workdir));
    assert_eq!(
        state.project_browser_error.as_deref(),
        Some("Browsing folders needs a running gateway")
    );
}

#[test]
fn the_desk_opens_at_most_four_panes_and_says_why() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.show_desk_panes();
    for index in 0..4 {
        assert_ne!(
            state.desk_push(desk_pane_of(index + 1, DeskPaneKind::File)),
            0
        );
    }
    assert_eq!(state.desk_push(desk_pane_of(5, DeskPaneKind::File)), 0);
    assert_eq!(state.desk_panes.len(), 4);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("You can open up to 4 panes at once.")
    );
}

#[test]
fn a_send_waiting_on_attachments_is_a_quiet_transcript_note() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.selected = Some(Session::new("s1".into(), "Plan"));
    state.composer = TextEdit::new("hello");
    state.attachments.push(ComposerAttachment {
        name: "notes.pdf".into(),
        path: String::new(),
        uploading: true,
        size: Some(1024),
    });
    state.connection = Connection::Online;
    state.send();
    let note = state.entries.last().expect("the note is in the transcript");
    assert!(matches!(note.role, Role::Notice));
    assert_eq!(note.text, "Attachments are still uploading");
    assert_eq!(
        note.notice.as_ref().map(|notice| notice.detail.as_str()),
        Some("Wait for 1 files to finish.")
    );
    assert!(state.composer_status.is_none());
}

#[test]
fn a_notice_row_unfolds_its_whole_text() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    assert!(!state.notice_open.contains(&9));
    state.toggle_notice(9);
    assert!(state.notice_open.contains(&9));
    state.toggle_notice(9);
    assert!(!state.notice_open.contains(&9));
}

#[test]
fn a_report_start_waits_for_the_receiver_check_and_a_lost_action_stays_applied() {
    let mut state = online_state();
    let (send, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(send);
    let mut tx = Tx::default();
    state.open_export_flow("report");
    let _ = actions.try_recv();
    let _ = actions.try_recv();
    state.apply(
        Update::ExportTurns {
            title: "Bug".into(),
            turns: serde_json::from_value(serde_json::json!([{"trace_id":"only"}])).unwrap(),
        },
        &mut tx,
    );
    state.export_description = TextEdit::new("Unexpected result");
    state.export_selected = vec!["only".into()];
    state.report_start();
    assert!(state.export_probe_waiting);
    assert!(actions.try_recv().is_err());
    state.apply(
        Update::BugProbe(
            serde_json::from_value(serde_json::json!({
                "reachable": true, "target": "https://example.test", "reason": ""
            }))
            .unwrap(),
        ),
        &mut tx,
    );
    assert!(!state.export_probe_waiting);
    assert!(matches!(actions.try_recv(), Ok(Action::StartReport { .. })));
    state.apply(
        Update::ReportStarted {
            report_id: "report".into(),
        },
        &mut tx,
    );
    state.apply(
        Update::ReportStatus(Box::new(
            serde_json::from_value(serde_json::json!({
                "report_id": "report", "phase": "deciding",
                "items": [{"id": "one", "kind": "suspected"}]
            }))
            .unwrap(),
        )),
        &mut tx,
    );
    let _ = actions.try_recv();
    state.report_decide();
    assert!(state.export_acting);
    let _ = actions.try_recv();
    state.apply(Update::ReportLost("offline".into()), &mut tx);
    assert!(state.export_acting);
    state.apply(
        Update::ReportStatus(Box::new(
            serde_json::from_value(serde_json::json!({
                "report_id": "report", "phase": "ready", "summary": {"classification": "clean"}
            }))
            .unwrap(),
        )),
        &mut tx,
    );
    assert!(!state.export_acting);
}

#[test]
fn an_import_rejection_is_said_and_an_empty_search_key_is_refused_where_the_reader_looks() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.apply(
        Update::ImportRejected("package is too big".into()),
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("package is too big")
    );
    state.onboard_open = true;
    state.submit_web_key("web_search", false);
    assert_eq!(state.onboard_status.as_deref(), Some("Enter the key first"));
}

#[test]
fn escape_preserves_provider_composition_then_peels_find_sheet_menu_and_settings() {
    let mut state = State::default();
    let mut tx = Tx::default();
    let escape = KeyEvent {
        key: Key::Escape,
        mods: rune::Mods::default(),
    };
    state.settings_open = true;
    state.settings_tab = SettingsTab::Providers;
    state.prov_filt_open = true;
    state.provider_candidates_for = Some("acme".into());
    state
        .provider_candidates_q
        .ime(&rune::Ime::Preedit("ni".into(), None, vec![]));
    assert!(!state.global_key(&escape, &mut tx));
    assert!(state.provider_candidates_for.is_some());
    state.provider_candidates_q.cancel_composition();
    state.open_find(None);
    assert!(state.global_key(&escape, &mut tx));
    assert!(!state.find_open);
    assert!(state.provider_candidates_for.is_some());
    assert!(state.global_key(&escape, &mut tx));
    assert!(state.provider_candidates_for.is_none());
    assert!(state.prov_filt_open);
    assert!(state.global_key(&escape, &mut tx));
    assert!(!state.prov_filt_open);
    assert!(state.settings_open);
    assert!(state.global_key(&escape, &mut tx));
    assert!(!state.settings_open);
}

#[test]
fn a_rejected_pin_restores_both_copies_of_the_row_and_clears_the_pending_write() {
    let mut state = online_state();
    state.sessions = vec![state.selected.clone().unwrap()];
    let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.toggle_session_pin("s1");
    assert!(state.sessions[0].pinned);
    state.apply(
        Update::PinFailed {
            session: "s1".into(),
            pinned: true,
            detail: "denied".into(),
        },
        &mut Tx::default(),
    );
    assert!(!state.sessions[0].pinned);
    assert!(!state.selected.unwrap().pinned);
    assert!(state.pin_pending.is_none());
}

#[test]
fn a_full_desk_does_not_bind_or_load_a_rejected_pane() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    for id in 1..=4 {
        assert_eq!(state.desk_push(desk_pane_of(id, DeskPaneKind::File)), id);
    }
    state.desk_next_id = 5;
    state.open_instance_in_desk("worker", "one");
    state.open_subagent_record("two");
    assert_eq!(state.desk_panes.len(), 4);
    assert_eq!(state.desk_active, Some(4));
    assert!(state.desk_instance_input.is_empty());
    assert!(state.desk_instance_turns.is_empty());
    assert!(actions.try_recv().is_err());
}

#[test]
fn a_restored_upgrade_uses_the_original_deadline_and_discards_the_expired_mark() {
    let mut prefs = rune::prefs::Prefs::memory();
    let t0 = crate::clock::now_ms() - 1_190_000;
    let raw = json!({"to": "2.0", "t0": t0}).to_string();
    prefs.set(PREFS_UPGRADE_MARK, &raw).unwrap();
    let mut state = State::default();
    state.adopt_prefs(prefs);
    assert!(state.poll_clock(1.0));
    assert!(state.upgrade_card.as_ref().unwrap().failure.is_none());
    assert!(state.poll_clock(11.0));
    assert!(state.upgrade_card.as_ref().unwrap().failure.is_some());
    assert!(state.upgrade_mark.is_none());
    assert!(state.upgrade_started_at.is_none());
    assert!(state.escape(&mut Tx::default()));
    assert!(state.upgrade_card.is_none());
}

#[test]
fn an_edit_opens_a_change_with_folded_context_and_the_diff_replaces_it() {
    let mut state = online_state();
    let old = "1\n2\n3\n4\n5\nold\n6\n7\n8\n9\n10\n";
    let new = "1\n2\n3\n4\n5\nnew\n6\n7\n8\n9\n10\n";
    state.event(TurnEvent::Tool {
        tool_call_id: "call-edit".into(),
        name: "edit_file".into(),
        arguments: serde_json::from_value(json!({
            "path": "/tmp/a.txt",
            "old_text": old,
            "new_text": new,
        }))
        .expect("the arguments"),
        display: None,
    });
    assert_eq!(state.desk_changes.len(), 1);
    let change = &state.desk_changes[0];
    assert_eq!(change.kind, "edit");
    assert_eq!(change.added, 1);
    assert_eq!(change.deleted, 1);
    assert!(matches!(
        change.hunks[0].rows[0],
        crate::diff::Row::Gap { .. }
    ));
    let call = state.tools.get("call-edit").expect("the call is open");
    assert_eq!(call.hunk.as_ref(), Some(&change.hunks[0]));

    let diff = "@@ -1,2 +1,2 @@\n keep\n-old\n+new";
    state.event(TurnEvent::ToolDone {
        tool_call_id: "call-edit".into(),
        result_preview: String::new(),
        truncated: false,
        ok: true,
        metadata: None,
        diff: Some(diff.into()),
        file_change: Some(crate::protocol::FileChange {
            path: "/tmp/a.txt".into(),
            after: new.into(),
            before: Some(old.into()),
        }),
        file_removed: None,
        file_written: None,
    });
    let change = &state.desk_changes[0];
    assert_eq!(change.added, 1);
    assert_eq!(change.deleted, 1);
    assert_eq!(change.hunks[0].rows.len(), 4);
    assert!(change.hunks.iter().all(|hunk| {
        hunk.rows
            .iter()
            .all(|row| !matches!(row, crate::diff::Row::Gap { .. }))
    }));
}

#[test]
fn a_write_onto_a_missing_file_is_a_new_file_with_folded_lines() {
    let mut state = online_state();
    let content = (1..=45)
        .map(|n| n.to_string())
        .collect::<Vec<_>>()
        .join("\n");
    state.event(TurnEvent::Tool {
        tool_call_id: "call-write".into(),
        name: "write_file".into(),
        arguments: serde_json::from_value(json!({
            "path": "/tmp/new.txt",
            "content": content,
        }))
        .expect("the arguments"),
        display: None,
    });
    state.event(TurnEvent::ToolDone {
        tool_call_id: "call-write".into(),
        result_preview: String::new(),
        truncated: false,
        ok: true,
        metadata: None,
        diff: None,
        file_change: Some(crate::protocol::FileChange {
            path: "/tmp/new.txt".into(),
            after: content,
            before: None,
        }),
        file_removed: None,
        file_written: None,
    });
    let change = &state.desk_changes[0];
    assert_eq!(change.kind, "add");
    assert_eq!(change.added, 45);
    assert!(
        matches!(change.hunks[0].rows.last(), Some(crate::diff::Row::Gap { lines }) if lines.len() == 5)
    );
}

#[test]
fn a_command_write_joins_the_change_row_and_a_removal_cancels_a_creation() {
    let mut state = online_state();
    state.event(TurnEvent::Tool {
        tool_call_id: "call-exec".into(),
        name: "exec".into(),
        arguments: serde_json::from_value(json!({"command": "touch /tmp/x"}))
            .expect("the arguments"),
        display: None,
    });
    state.event(TurnEvent::ToolDone {
        tool_call_id: "call-exec".into(),
        result_preview: String::new(),
        truncated: false,
        ok: true,
        metadata: None,
        diff: None,
        file_change: None,
        file_removed: None,
        file_written: Some(vec![FileWritten {
            path: "/tmp/x".into(),
            created: true,
            added: Some(2),
            removed: Some(0),
            diff: Some("@@ -0,0 +1,2 @@\n+a\n+b".into()),
        }]),
    });
    let change = &state.desk_changes[0];
    assert_eq!(change.kind, "add");
    assert_eq!(change.added, 2);
    assert_eq!(change.hunks.len(), 1);

    state.event(TurnEvent::Tool {
        tool_call_id: "call-rm".into(),
        name: "exec".into(),
        arguments: serde_json::from_value(json!({"command": "rm /tmp/y"})).expect("the arguments"),
        display: None,
    });
    state.event(TurnEvent::ToolDone {
        tool_call_id: "call-rm".into(),
        result_preview: String::new(),
        truncated: false,
        ok: true,
        metadata: None,
        diff: None,
        file_change: None,
        file_removed: Some(vec![crate::protocol::FileRemoval {
            path: "/tmp/thing.md".into(),
            before: Some("one\ntwo\n".into()),
        }]),
        file_written: None,
    });
    let removed = state
        .desk_changes
        .iter()
        .find(|change| change.path == "/tmp/thing.md")
        .expect("the removed file is listed");
    assert_eq!(removed.kind, "delete");
    assert_eq!(removed.deleted, 2);
    assert!(
        removed.hunks[0]
            .rows
            .iter()
            .any(|row| matches!(row, crate::diff::Row::Removed { .. }))
    );
}

#[test]
fn a_wrapped_tool_call_runs_the_inner_tool_and_marks_how_it_came() {
    let mut state = online_state();
    state.event(TurnEvent::Tool {
        tool_call_id: "call-wrap".into(),
        name: "tool_call".into(),
        arguments: serde_json::from_value(json!({
            "name": "read_file",
            "arguments": "{\"path\":\"/tmp/wrapped.txt\"}",
        }))
        .expect("the arguments"),
        display: None,
    });
    let call = state.tools.get("call-wrap").expect("the call is stored");
    assert_eq!(call.name, "read_file");
    assert!(call.via);
    assert_eq!(call.path.as_deref(), Some("/tmp/wrapped.txt"));
}

#[test]
fn a_diff_gap_toggle_opens_and_folds_the_hidden_lines() {
    let mut state = online_state();
    let before = state.revision;
    state.toggle_diff_gap("change:/tmp/a.txt:0:0".into());
    assert!(state.diff_gaps.contains("change:/tmp/a.txt:0:0"));
    assert!(state.revision > before);
    state.toggle_diff_gap("change:/tmp/a.txt:0:0".into());
    assert!(!state.diff_gaps.contains("change:/tmp/a.txt:0:0"));
}
