//! Shared Raven Rune application for the native window and the browser host.

#![deny(unsafe_code)]

pub mod app;
pub mod brand;
pub mod clock;
pub mod cron;
pub mod diff;
pub mod download;
#[cfg(not(target_arch = "wasm32"))]
pub mod gateway;
#[cfg(target_arch = "wasm32")]
pub mod gateway_web;
pub mod i18n;
pub mod icons;
#[cfg(not(target_arch = "wasm32"))]
pub mod launch;
pub mod memory_figure;
#[cfg(not(target_arch = "wasm32"))]
pub mod native;
pub mod persist;
pub mod picker;
pub mod protocol;
pub mod rpc;
pub mod view;

pub use rune::{App, AppSpec};

use crate::app::State;

fn open_download(state: &mut State, requests: Vec<(String, String)>, _tx: &mut rune::Tx) {
    for (url, _file_name) in requests {
        #[cfg(target_arch = "wasm32")]
        {
            let _ = _tx;
            if let Err(message) = download::trigger(&url, &_file_name) {
                let message = crate::i18n::localize(message);
                state.error = Some(crate::i18n::fill(
                    "Could not start the download: {message}",
                    &[("message", &message)],
                ));
                state.download_notice = Some(crate::i18n::fill(
                    "Download failed: {message}",
                    &[("message", &message)],
                ));
            } else {
                state.download_notice = Some("Download started.".into());
            }
        }
        #[cfg(not(target_arch = "wasm32"))]
        {
            let _ = _tx;
            if state.dispatch(crate::app::Action::DownloadFile {
                url,
                file_name: _file_name,
            }) {
                state.download_notice = Some("Downloading export...".into());
            }
        }
    }
}

fn poll(state: &mut State, seconds: f64, tx: &mut rune::Tx) -> bool {
    let folded = state.phone_bar.folded;
    let mut active = state.poll_clock(seconds);
    if state.onboard_closing {
        tx.wake_after(std::time::Duration::from_millis(16));
        active = true;
    }
    if folded != state.phone_bar.folded && view::motion_allowed() {
        tx.animated();
    }
    active |= state.poll_memory_figure(seconds, tx);
    let downloads = state.take_downloads();
    open_download(state, downloads, tx);
    active |= state.poll_exports(seconds);
    active |= state.poll_browser_watch(seconds);
    active |= state.poll_lightbox(seconds, tx);
    active |= state.poll_provider_oauth(seconds);
    active |= state.poll_import(seconds);
    active |= state.poll_agent_installs(seconds);
    active |= state.poll_subagent_instance(seconds);
    active |= state.poll_desk_instance(seconds);
    active |= state.poll_trajectory(seconds);
    active |= state.poll_trajectory_replay(seconds, tx);
    active |= state.poll_find(seconds, tx);
    active |= state.poll_confirm(tx);
    active |= state.poll_skills(seconds, tx);
    active |= state.poll_channel_qr(seconds);
    active |= state.poll_tasks(seconds);
    active |= state.poll_task_desk(seconds);
    active |= state.poll_chunk_search(seconds, tx);
    active |= state.poll_realtime();
    active |= state.poll_machine_install(seconds, tx);
    if active {
        tx.wake_after_key(
            rune::WakeKey::new(1),
            std::time::Duration::from_millis(1000),
        );
    }
    active
}

fn global_key(state: &mut State, event: &rune::KeyEvent, tx: &mut rune::Tx) -> bool {
    state.global_key(event, tx)
}

fn clarify_batch_scene(state: &mut State) {
    state.demo();
    let request = serde_json::from_value(serde_json::json!({
        "conversation_id": "demo:checks",
        "request_id": "clarify-build",
        "question": "Which build?",
        "choices": ["Debug", "Release"],
        "total": 3,
        "batch": [
            {"question": "Which build?", "choices": ["Debug", "Release"]},
            {"question": "Which targets?", "choices": ["Linux", "Mac"], "multi_select": true},
            {"question": "Any other notes?", "choices": []}
        ]
    }))
    .expect("valid sample question");
    state.apply(
        app::Update::Clarify(Box::new(request)),
        &mut rune::Tx::default(),
    );
}

/// The preview scene with the memory page on the hosted store, waiting for
/// its key: the panel a reader meets before the cloud backend answers.
fn memory_cloud_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.backend = Some("everos-cloud".into());
        stats.cloud_key_set = false;
    }
}

/// The preview scene with memory on EverMe, not yet connected.
fn memory_everme_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.backend = Some("everme".into());
        stats.everme_status = Some("unavailable".into());
    }
}

/// The preview scene whose memory store says where the memories live.
fn memory_note_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.local_running = true;
        stats.note = Some("The memory plugin is not installed.".into());
    }
}

/// The preview scene whose memory store could not be read.
fn memory_error_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.local_running = true;
    }
    state.memory_items = Some(Vec::new());
    state.memory_error = Some("The memory service did not answer.".into());
}

/// The preview scene with a memory store to browse: one episode with scores
/// and one agent case with its approach and insight.
fn memory_store_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.local_running = true;
    }
    state.memory_items = Some(vec![
        crate::protocol::MemoryItem {
            id: "ep-1".into(),
            kind: "episode".into(),
            subject: "Shipped the release checks".into(),
            summary: "The release checks ran on the tag.".into(),
            body: "The checks ran on every tag and the notes stayed in step.".into(),
            key_insight: String::new(),
            timestamp: Some("2026-12-27 09:30".into()),
            score: Some(0.912),
            session_id: Some("demo:checks".into()),
            profile_data: None,
            quality_score: Some(0.6),
            confidence: Some(0.85),
            maturity_score: Some(0.42),
        },
        crate::protocol::MemoryItem {
            id: "ac-1".into(),
            kind: "agent_case".into(),
            subject: "Cut the release".into(),
            summary: "How the release was cut.".into(),
            body: "Bump the version, then run the checks.".into(),
            key_insight: "The notes ship with the tag.".into(),
            timestamp: Some("2026-12-27 10:00".into()),
            score: None,
            session_id: Some("demo:checks".into()),
            profile_data: None,
            quality_score: None,
            confidence: Some(0.9),
            maturity_score: None,
        },
    ]);
    state.memory_total = 45;
    state.memory_selected = Some("ep-1".into());
}

/// The preview scene with EverMe connected and its memories browsable, so
/// the lookup can be tried by topic or by session.
fn memory_everme_ready_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.backend = Some("everme".into());
        stats.everme_status = Some("ready".into());
        stats.available_backends.push("everme".into());
    }
    state.memory_items = Some(vec![crate::protocol::MemoryItem {
        id: "ev-1".into(),
        kind: "episode".into(),
        subject: "A release on EverMe".into(),
        summary: "Stored in the hosted memory.".into(),
        body: String::new(),
        key_insight: String::new(),
        timestamp: Some("2026-12-27 09:30".into()),
        score: None,
        session_id: Some("demo:checks".into()),
        profile_data: None,
        quality_score: None,
        confidence: None,
        maturity_score: None,
    }]);
    state.memory_total = 1;
}

/// The preview scene whose task board spans two conversations, so the
/// board's session filter has something to narrow.
fn tasks_sessions_scene(state: &mut State) {
    state.demo();
    if let Some(boards) = state.boards.as_mut() {
        let now = crate::clock::now_ms() as i64;
        boards.cards.push(crate::protocol::TaskBoardCard {
            session_key: "demo:notes".into(),
            session_title: "Sort the project notes".into(),
            group_id: "g1".into(),
            title: "Sort the notes".into(),
            summary: "Group the project notes by topic.".into(),
            status: "idle".into(),
            category: "idle".into(),
            created_at: now - 4 * 3_600_000,
            updated_at: now - 3 * 3_600_000,
            running_since_ms: None,
            events: 1,
            sub_agents: 0,
        });
    }
}

/// The preview scene whose needs-you group asks no named question, so the
/// group-level Ignore sits beside Answer.
fn tasks_no_questions_scene(state: &mut State) {
    state.demo();
    if let Some(board) = state.task_boards.get_mut("demo:checks") {
        for group in board.board.groups.iter_mut() {
            for step in group.steps.iter_mut() {
                step.questions.clear();
            }
        }
    }
}

/// The preview scene with EverMe connected but nothing loaded yet, so the
/// lookup hints have their say.
fn memory_everme_empty_scene(state: &mut State) {
    memory_everme_ready_scene(state);
    state.memory_items = Some(Vec::new());
    state.memory_total = 0;
    state.memory_selected = None;
}

/// The preview scene in the same empty EverMe lookup, reading by session.
fn memory_everme_session_scene(state: &mut State) {
    memory_everme_empty_scene(state);
    state.memory_by_session = true;
}

/// The preview scene in an EverMe session lookup with a page after this one.
fn memory_everme_session_page_scene(state: &mut State) {
    memory_everme_ready_scene(state);
    state.memory_by_session = true;
    state.memory_query = rune::TextEdit::new("cli:task-A");
    state.memory_next_page = Some(2);
}

/// The preview scene with a profile to read: one item and no list column.
fn memory_profile_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.local_running = true;
    }
    state.memory_kind = "profile".into();
    let mut data = serde_json::Map::new();
    data.insert("name".into(), serde_json::Value::String("Ada".into()));
    data.insert("topics".into(), serde_json::json!(["coffee", "trails"]));
    state.memory_items = Some(vec![crate::protocol::MemoryItem {
        id: "pf-1".into(),
        kind: "profile".into(),
        subject: "Your profile".into(),
        summary: String::new(),
        body: String::new(),
        key_insight: String::new(),
        timestamp: Some("2026-12-27 09:30".into()),
        score: None,
        session_id: None,
        profile_data: Some(data),
        quality_score: None,
        confidence: None,
        maturity_score: None,
    }]);
    state.memory_total = 1;
}

/// The preview scene in the middle of a backend switch: the old store's rows
/// are gone and the pane draws the wait.
fn memory_switching_scene(state: &mut State) {
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.backend = Some("everos-cloud".into());
        stats.cloud_key_set = true;
    }
    state.memory_switching = true;
    state.memory_switch_busy = true;
    state.memory_items = None;
}

/// The preview scene with another page of the trajectory list to read, and a
/// scan, a cut head and a fault for the status line to name.
fn trajectory_paged_scene(state: &mut State) {
    state.demo();
    state.trajectory_next_cursor = Some("demo-cursor".into());
    state.trajectory_complete = false;
    state.trajectory_index_state = Some(crate::protocol::TrajectoryIndexState {
        phase: "scanning".into(),
        scanned_bytes: 2 * 1024 * 1024,
        total_bytes: 8 * 1024 * 1024,
        head_truncated: 3,
        ..Default::default()
    });
    if let Some(trajectory) = state.trajectory_state.as_mut() {
        trajectory.recording_enabled = false;
    }
    state.trajectory_block_meta.insert(
        "content".into(),
        crate::app::TrajectoryBlockMeta {
            renderer: "json".into(),
            availability: "available".into(),
            integrity: vec!["artifact_missing".into()],
            truncated: true,
            total_items: Some(9),
            reason: None,
        },
    );
    state.trajectory_fault = Some("The index worker stopped.".into());
}

/// The preview scene whose trajectory could not be read at all.
fn trajectory_fault_scene(state: &mut State) {
    state.demo();
    state.trajectory_entries = None;
    state.trajectory_detail = None;
    state.trajectory_selected = None;
    state.refresh_trajectory_waterfall_from_entries();
    state.trajectory_fault = Some("The index could not be read.".into());
}

/// The preview scene with a long trajectory: many entries and many blocks,
/// far more than fit a screen at once.
fn trajectory_long_scene(state: &mut State) {
    state.demo();
    let time = |seconds: u64| -> String {
        let total = 6 * 3600 + seconds;
        format!(
            "2026-12-17T{:02}:{:02}:{:02}Z",
            total / 3600,
            (total % 3600) / 60,
            total % 60
        )
    };
    let rows: Vec<crate::protocol::TrajectoryEntry> = (1..=300)
        .map(|n| {
            let start = n as u64 * 2;
            crate::protocol::TrajectoryEntry {
                entry_id: format!("entry-{n}"),
                revision: n as u64,
                sort_key: vec![serde_json::json!(time(start)), serde_json::json!(n)],
                kind: "llm.output".into(),
                span_name: "llm.call".into(),
                slot: "llm.output".into(),
                trace_id: "demo-trace".into(),
                span_id: format!("span-{n}"),
                turn_span_id: Some(format!("T{n}")),
                turn_number: Some((n / 10 + 1) as u64),
                origin: "main".into(),
                event_time: time(start),
                operation_status: "ok".into(),
                operation_start: Some(time(start)),
                operation_end: Some(time(start + 1)),
                preview: Some(format!("model.turn.{n}")),
                ..Default::default()
            }
        })
        .collect();
    state.trajectory_entries = Some(rows);
    state.trajectory_entries_version += 1;
    state.refresh_trajectory_waterfall_from_entries();
    state.trajectory_selected = Some("entry-1".into());
    let blocks: Vec<crate::protocol::TrajectoryBlockDescriptor> = (1..=60)
        .map(|n| crate::protocol::TrajectoryBlockDescriptor {
            id: format!("block-{n}"),
            renderer: "text".into(),
            availability: "available".into(),
            preview: Some(serde_json::json!(format!("block {n}"))),
            ..Default::default()
        })
        .collect();
    if let Some(detail) = state.trajectory_detail.as_mut() {
        detail.entry_revision = 1;
        detail.blocks = blocks;
    }
    state.trajectory_blocks.clear();
    state.trajectory_block_cursors.clear();
    state.trajectory_detail_version += 1;
}

/// The preview scene whose relations block names another entry the list
/// holds, and one it does not, so both links and plain text are drawn.
fn trajectory_relations_scene(state: &mut State) {
    state.demo();
    state.open_trajectory();
}

/// The preview scene showing the agent-grouped waterfall.
fn trajectory_waterfall_scene(state: &mut State) {
    state.demo();
    for agent in &state.trajectory_waterfall.agents {
        state.trajectory_agent_folds.insert(agent.key.clone(), true);
    }
    if let Some(agent) = state.trajectory_waterfall.agents.first()
        && let Some(turn) = agent.turns.first()
    {
        state
            .trajectory_open_turns
            .insert(crate::app::trajectory::turn_key(agent, turn));
    }
    state.refresh_trajectory_waterfall_from_entries();
    state.open_trajectory();
}

/// The preview scene with a long single-agent waterfall to window.
fn trajectory_waterfall_long_scene(state: &mut State) {
    state.demo();
    let time = |seconds: u64| -> String {
        let total = 6 * 3600 + seconds;
        format!(
            "2026-12-17T{:02}:{:02}:{:02}Z",
            total / 3600,
            (total % 3600) / 60,
            total % 60
        )
    };
    let rows: Vec<crate::protocol::TrajectoryEntry> = (1..=300)
        .map(|n| {
            let start = (n * 2) as u64;
            crate::protocol::TrajectoryEntry {
                entry_id: format!("entry-{n}"),
                revision: n as u64,
                sort_key: vec![serde_json::json!(time(start)), serde_json::json!(n)],
                kind: "llm.output".into(),
                span_name: "llm.call".into(),
                slot: "llm.output".into(),
                trace_id: "demo-trace".into(),
                span_id: format!("span-{n}"),
                turn_span_id: Some(format!("T{n}")),
                turn_number: Some(n as u64),
                origin: "main".into(),
                event_time: time(start),
                preview: Some(format!("Step {n}")),
                operation_status: "ok".into(),
                operation_start: Some(time(start)),
                operation_end: Some(time(start + 1)),
                ..Default::default()
            }
        })
        .collect();
    state.trajectory_entries = Some(rows);
    state.trajectory_entries_version += 1;
    state.trajectory_selected = Some("entry-1".into());
    if let Some(detail) = state.trajectory_detail.as_mut() {
        detail.entry_revision = 1;
    }
    state.refresh_trajectory_waterfall_from_entries();
    state.open_trajectory();
}

fn import_scene(state: &mut State, running: bool, submitted: u64, failed: u64) {
    state.demo();
    state.import_status = Some(
        serde_json::from_value(serde_json::json!({
            "running":running,"total":10,"submitted":submitted,"failed":failed,
            "platforms":["local"],"tier":"memory_files",
            "current":{"platform":"local","sent":3,"total":6},
            "phases":{"status":"done","errors":[]}
        }))
        .expect("preview import status"),
    );
}

fn import_running_scene(state: &mut State) {
    import_scene(state, true, 4, 0);
}

fn import_paused_scene(state: &mut State) {
    import_scene(state, false, 4, 0);
}

fn import_finished_scene(state: &mut State) {
    import_scene(state, false, 9, 1);
}

fn import_duplicate_scene(state: &mut State) {
    state.demo();
    state.apply(
        app::Update::Imported {
            session_key: "imported:demo".into(),
            title: "Example".into(),
            duplicate: true,
        },
        &mut rune::Tx::default(),
    );
}

fn export_scene(state: &mut State) {
    state.demo();
    state.open_export();
    let turns = serde_json::from_value(serde_json::json!([
        {"trace_id":"first","number":1,"start":"2026-05-01T09:15:00Z","input_preview":"Review the change","stopped_by":"wall_clock"},
        {"trace_id":"live","number":2,"input_preview":"Check the tests","in_progress":true},
        {"trace_id":"failed","number":3,"input_preview":"Try again","failure":"timeout"}
    ])).expect("preview turns");
    state.apply(
        app::Update::ExportTurns {
            title: "Demo".into(),
            turns,
        },
        &mut rune::Tx::default(),
    );
}

/// The onboarding model step on the Azure provider's add form: the address and
/// key it wants, plus the Azure deployment and API version fields.
fn onboard_azure_scene(state: &mut State) {
    state.demo();
    if let Some(options) = state.models.as_mut()
        && let Ok(provider) = serde_json::from_value(serde_json::json!({
            "slug": "azure_openai",
            "name": "Azure OpenAI",
            "auth_type": "endpoint",
            "needs_api_base": true
        }))
    {
        options.providers.retain(|row| row.slug != "azure_openai");
        options.providers.push(provider);
    }
    state.onboard_checked = true;
    state.open_onboard();
    state.onboard_select_provider("azure_openai");
}

/// The export scene on its package page with a job running, so closing asks.
fn export_working_scene(state: &mut State) {
    export_scene(state);
    state.export_step = "export".into();
    state.export_job = Some("job-demo".into());
    state.export_job_status = Some(
        serde_json::from_value(serde_json::json!({
            "job_id": "job-demo",
            "state": "running",
            "phase": "collecting"
        }))
        .expect("preview export status"),
    );
}

/// The preview scene with the onboarding wizard open on a provider and model
/// already chosen, and a search key on file, so both steps can be read.
fn onboard_scene(state: &mut State) {
    state.demo();
    state.provider = Some("acme".into());
    if let Some(options) = state.models.as_mut() {
        options.provider = "acme".into();
        options.model = "acme-chat-1".into();
        if let Some(provider) = options.providers.iter_mut().find(|p| p.slug == "acme") {
            provider.authenticated = true;
        }
    }
    state.settings_raw = serde_json::json!({
        "tools": {"web": {"providers": {"serper": {"apiKey": "demo-search-key"}}}}
    })
    .as_object()
    .cloned()
    .unwrap_or_default();
    state.onboard_checked = true;
    state.onboard_open = true;
    state.onboard_step = 0;
    state.onboard_status = None;
}

fn onboard_full_scene(state: &mut State) {
    onboard_scene(state);
    state.onboard_full = true;
    state.everos_roles = Some(protocol::EverosRoles {
        available: true,
        owned: true,
        ..Default::default()
    });
    state.extagents_rows = Some(
        serde_json::from_value(serde_json::json!([
            {"name":"Local agent", "preset":"local", "kind":"cli", "probe_status":"ok"},
            {"name":"Remote agent", "kind":"cli", "probe_status":"ok"}
        ]))
        .expect("preview agents"),
    );
    state.import_scan = Some(
        serde_json::from_value(serde_json::json!({
            "platforms":[{"platform":"local","scannable":true,"memory_files":5,"skills":2}]
        }))
        .expect("preview scan"),
    );
}

/// The preview scene with the browser page open on a running tab, with its
/// frame and tabs to read.
fn browser_scene(state: &mut State) {
    state.demo();
    let url = "https://raven.evermind.ai/docs/checks";
    state.browser = Some(crate::protocol::BrowserState {
        ok: true,
        url: Some(url.into()),
        title: Some("Release checks - Raven".into()),
        started: Some(true),
        headful: Some(false),
        available: Some(true),
        reason: None,
        loading: Some(false),
        can_back: Some(true),
        can_forward: Some(false),
        tab_count: Some(2),
        error: None,
    });
    state.browser_tabs = Some(vec![
        crate::protocol::BrowserTab {
            id: Some(1),
            index: 0,
            url: url.into(),
            title: "Release checks - Raven".into(),
            active: true,
            loading: Some(false),
        },
        crate::protocol::BrowserTab {
            id: Some(2),
            index: 1,
            url: "https://raven.evermind.ai/docs".into(),
            title: "Raven docs".into(),
            active: false,
            loading: None,
        },
    ]);
    let (w, h, data) = rpc::decode_image_bytes(include_bytes!("../assets/raven.png")).unwrap();
    state.browser_favicons.push((
        "https://raven.evermind.ai".into(),
        rune::Pixels::from_rgba(w, h, data),
    ));
    state.browser_url = rune::TextEdit::new(url);
    state.browser_pixels = Some(browser_frame());
    state.open_browser();
}

fn browser_frame() -> rune::Pixels {
    const WIDTH: u32 = 64;
    const HEIGHT: u32 = 40;
    let mut pixels = Vec::with_capacity((WIDTH * HEIGHT * 4) as usize);
    for y in 0..HEIGHT {
        for x in 0..WIDTH {
            let ink: u8 = if y < 8 {
                220
            } else if x < 8 {
                90
            } else {
                32
            };
            pixels.extend_from_slice(&[ink, ink.saturating_sub(8), ink.saturating_sub(16), 255]);
        }
    }
    rune::Pixels::from_rgba(WIDTH, HEIGHT, pixels)
}

/// The preview scene with a desk task open on a running graph of three
/// layers, so the live summary, interrupt action and node states are shown.
fn dag_scene(state: &mut State) {
    state.demo();
    let now = crate::clock::now_ms() as i64;
    state.dag_runs = Some(vec![crate::protocol::DagRunRow {
        id: "run-1".into(),
        kind: "dag".into(),
        task_summary: Some("Check the release checks".into()),
        status: "running".into(),
    }]);
    state.dag_selected = Some("run-1".into());
    state.dag_snapshot = Some(crate::protocol::DagRunSnapshot {
        run_id: "run-1".into(),
        finalized: false,
        task_summary: Some("Check the release checks".into()),
        files: vec![
            crate::protocol::DagSnapshotNode {
                node: "read_notes".into(),
                subagent: "hermes".into(),
                depends_on: Vec::new(),
                status: "completed".into(),
                node_summary: Some("The notes name version 1.4.".into()),
                error: None,
                instance: Some("notes-session".into()),
                started_at: Some(now - 60_000),
                ended_at: Some(now - 48_000),
                prompt_template: Some("Read {{ inputs.topic }}".into()),
                inputs: Some(
                    [(
                        "topic".to_owned(),
                        serde_json::Value::String("release notes".into()),
                    )]
                    .into_iter()
                    .collect(),
                ),
                ..Default::default()
            },
            crate::protocol::DagSnapshotNode {
                node: "compare".into(),
                subagent: "researcher".into(),
                depends_on: vec!["read_notes".into()],
                status: "running".into(),
                node_summary: Some("Comparing the notes with the build.".into()),
                error: None,
                instance: Some("review-session".into()),
                started_at: Some(now - 48_000),
                selected_routes: Some(vec!["publish".into()]),
                ..Default::default()
            },
            crate::protocol::DagSnapshotNode {
                node: "summarize".into(),
                subagent: "hermes".into(),
                depends_on: vec!["compare".into()],
                status: "pending".into(),
                node_summary: None,
                error: None,
                ..Default::default()
            },
        ],
        summary: crate::protocol::DagSummary {
            total: 3,
            completed: 1,
            failed: 0,
            skipped: 0,
            cancelled: 0,
        },
    });
    state.dag_node = Some(crate::protocol::DagNodeDetail {
        run_id: "run-1".into(),
        node: "read_notes".into(),
        prompt: Some("Read the release notes and flag anything stale.".into()),
        prompt_file: None,
        output: Some("The notes name version 1.4 while the build is 1.5.".into()),
        output_file: None,
        output_chars: 62,
        output_truncated: false,
        status: Some("completed".into()),
        error: None,
        messages: vec![crate::protocol::SubagentMessage {
            role: "user".into(),
            text: "Read the release notes.".into(),
            ..Default::default()
        }],
    });
    state.open_demo_graph();
}

/// The preview scene with the desk open on a delivered file, the demo file
/// panes and one unread change, so its tabs and panes can be walked.
fn desk_scene(state: &mut State) {
    state.demo();
    state.desk_deliverables = Some(vec![crate::protocol::Deliverable {
        path: "/tmp/demo/release-notes.md".into(),
        name: "release-notes.md".into(),
        title: Some("Release notes".into()),
        description: Some("The notes this release carries.".into()),
        size: 1284,
        media_type: "text/markdown".into(),
        download_path: "/files/release-notes.md".into(),
        created_at: "2026-12-17T06:00:00Z".into(),
        missing: false,
    }]);
    state.toggle_desk();
}

/// The preview scene after the reader left one conversation and came back:
/// the two desk windows and the earlier graph run come from the saved session
/// view, and the restored desk bodies come from the demo files again.
fn session_restore_scene(state: &mut State) {
    state.demo();
    state.select_dag("run-old");
    state.toggle_desk();
    let mut tx = rune::Tx::default();
    state.apply(
        crate::app::Update::Opened {
            session: crate::protocol::Session::new("demo:notes".into(), "Sort the project notes"),
            messages: Vec::new(),
            knowledge: Vec::new(),
        },
        &mut tx,
    );
    state.apply(
        crate::app::Update::Opened {
            session: crate::protocol::Session::new(
                "demo:checks".into(),
                "Review the release checks",
            ),
            messages: Vec::new(),
            knowledge: Vec::new(),
        },
        &mut tx,
    );
    assert_eq!(state.desk_panes.len(), 2);
    assert_eq!(state.dag_selected.as_deref(), Some("run-old"));
    assert!(
        state
            .desk_panes
            .iter()
            .all(|pane| !pane.loading && !pane.body.is_empty())
    );
    state.dag_runs = Some(vec![
        crate::protocol::DagRunRow {
            id: "run-old".into(),
            kind: "dag".into(),
            task_summary: Some("Check the release notes".into()),
            status: "completed".into(),
        },
        crate::protocol::DagRunRow {
            id: "run-new".into(),
            kind: "dag".into(),
            task_summary: Some("Ship the release checks".into()),
            status: "running".into(),
        },
    ]);
    state.dag_snapshot = Some(crate::protocol::DagRunSnapshot {
        run_id: "run-old".into(),
        finalized: true,
        task_summary: Some("Check the release notes".into()),
        files: vec![crate::protocol::DagSnapshotNode {
            node: "read_old".into(),
            subagent: "hermes".into(),
            depends_on: Vec::new(),
            status: "completed".into(),
            node_summary: Some("The older run read the notes.".into()),
            error: None,
            ..Default::default()
        }],
        summary: crate::protocol::DagSummary {
            total: 1,
            completed: 1,
            failed: 0,
            skipped: 0,
            cancelled: 0,
        },
    });
}

/// The session restore scene with the restored graph run open.
fn session_restore_dag_scene(state: &mut State) {
    session_restore_scene(state);
    state.open_demo_graph();
}

/// The preview scene whose browser address opened the connections hub.
fn web_connections_scene(state: &mut State) {
    state.demo();
    state.show_web_route(crate::app::WebRoute::View(crate::app::WebView::Connections));
}

/// The preview scene whose browser address opened a file preview window.
fn preview_window_scene(state: &mut State) {
    state.demo();
    let route = crate::app::WebRoute::Preview {
        path: "/work/raven/notes.md".into(),
        session: None,
    };
    state.show_web_route(route.clone());
    state.enter_web_route(route);
}

/// The preview scene with the trajectory page open on a loaded page of a
/// list block and blocks drawn by the message and reference renderers.
fn trajectory_scene(state: &mut State) {
    state.demo();
    if let Some(detail) = state.trajectory_detail.as_mut() {
        detail.blocks.insert(
            1,
            crate::protocol::TrajectoryBlockDescriptor {
                id: "candidates".into(),
                renderer: "items".into(),
                availability: "available".into(),
                preview: Some(serde_json::json!([{"name": "release checks"}])),
                total_items: Some(2),
                ..Default::default()
            },
        );
        detail.blocks.insert(
            2,
            crate::protocol::TrajectoryBlockDescriptor {
                id: "hits".into(),
                renderer: "references".into(),
                availability: "available".into(),
                preview: Some(serde_json::json!([
                    {"key": "notes", "ref": "/work/raven/notes.md", "kind": "file"}
                ])),
                total_items: Some(2),
                ..Default::default()
            },
        );
    }
    state.trajectory_blocks.insert(
        "candidates".into(),
        serde_json::json!({
            "items": [
                {"name": "release checks"},
                {"name": "session tests"}
            ],
            "offset": 0
        }),
    );
    state.trajectory_blocks.insert(
        "hits".into(),
        serde_json::json!({
            "items": [
                {"key": "notes", "ref": "/work/raven/notes.md", "kind": "file"},
                {"key": "page", "ref": 2, "kind": "page"}
            ]
        }),
    );
    if let Some(agent) = state.trajectory_waterfall.agents.first()
        && let Some(turn) = agent.turns.first()
    {
        state
            .trajectory_open_turns
            .insert(crate::app::trajectory::turn_key(agent, turn));
    }
    state.refresh_trajectory_waterfall_from_entries();
    state.open_trajectory();
}

fn live_row_scene(state: &mut State) {
    state.demo();
    state.running = true;
    state.turn_started = Some(0.0);
    state.clock_s = 5.0;
    state.turn_verb_seed = 0;
}

/// The new-session screen with a folder staged and options to pick, so the
/// staged chips and menus can be walked before anything is created.
fn draft_scene(state: &mut State) {
    state.demo();
    state.start_draft(Some("/work/raven".into()));
    state.tier_options = vec![
        crate::protocol::SessionModeOption {
            id: "medium".into(),
            name: None,
            description: None,
        },
        crate::protocol::SessionModeOption {
            id: "high".into(),
            name: None,
            description: None,
        },
        crate::protocol::SessionModeOption {
            id: "max".into(),
            name: None,
            description: None,
        },
    ];
    state.effort_options = vec!["low".into(), "high".into()];
    if let Some(options) = state.models.as_mut() {
        options.model = "acme-chat-1".into();
        options.provider = "acme".into();
        for provider in &mut options.providers {
            provider.is_current = provider.slug == "acme";
            if provider.slug == "acme" && !provider.models.iter().any(|m| m == "acme-chat-2") {
                provider.models.push("acme-chat-2".into());
            }
        }
    }
}

/// The Agent Hub scene: a Mira preset family with a connected member and
/// unconfigured members split across sections, and a failed test with a
/// named fix and a timestamp.
fn agent_hub_scene(state: &mut State) {
    state.demo();
    let now = crate::clock::now_ms();
    let template = state
        .extagents_rows
        .as_ref()
        .and_then(|rows| rows.iter().find(|row| row.name == "mira_agent"))
        .cloned();
    let Some(template) = template else {
        return;
    };
    let mut connected = template.clone();
    connected.name = "mirasim_claude".into();
    connected.preset = Some("mirasim_claude".into());
    connected.kind = "acp".into();
    connected.description = "Claude Code through Mira.".into();
    connected.enabled = true;
    connected.configured = true;
    connected.group = "installed".into();
    connected.probe_status = "ready".into();
    connected.probe_detail = String::new();
    connected.machine = None;
    connected.last_test_ok = Some(true);
    connected.last_test_detail = Some(String::new());
    connected.last_test_at_ms = Some(now.saturating_sub(5 * 60_000));
    connected.last_test_remedy = None;
    let mut failed = template.clone();
    failed.name = "qwen_code".into();
    failed.preset = Some("qwen_code".into());
    failed.kind = "acp".into();
    failed.description = "Qwen Code with a model fix waiting.".into();
    failed.enabled = true;
    failed.configured = true;
    failed.group = "installed".into();
    failed.probe_status = "ready".into();
    failed.probe_detail = String::new();
    failed.machine = None;
    failed.last_test_ok = Some(false);
    failed.last_test_detail = Some(
        "its model provider does not serve the model it is set to use; pick another model: run `qwen` in a terminal and type `/auth` there, then connect again.".into(),
    );
    failed.last_test_at_ms = Some(now.saturating_sub(2 * 3_600_000));
    failed.last_test_remedy = Some(crate::protocol::Remedy {
        kind: "model".into(),
        command: "qwen".into(),
        then: "/auth".into(),
        needs: String::new(),
        found: String::new(),
    });
    let member = |name: &str, probe: &str| {
        let mut row = template.clone();
        row.name = name.into();
        row.preset = Some(name.into());
        row.kind = "acp".into();
        row.description = format!("{name} through Mira.");
        row.enabled = false;
        row.configured = false;
        row.group = if probe == "missing" {
            "uninstalled".into()
        } else {
            "available".into()
        };
        row.probe_status = probe.into();
        row.probe_detail = if probe == "missing" {
            "the mirasim command was not found on this computer".into()
        } else {
            String::new()
        };
        row.machine = None;
        row.installation = None;
        row.last_test_ok = None;
        row.last_test_detail = None;
        row.last_test_at_ms = None;
        row.last_test_remedy = None;
        row.model = None;
        row.model_choices.clear();
        row.effort = None;
        row.effort_choices.clear();
        row.model_source = "fixed".into();
        row
    };
    let mut installable = template.clone();
    installable.name = "codex".into();
    installable.preset = Some("codex".into());
    installable.kind = "cli".into();
    installable.description = "OpenAI Codex, not installed yet.".into();
    installable.enabled = false;
    installable.configured = false;
    installable.group = "uninstalled".into();
    installable.probe_status = "missing".into();
    installable.probe_detail = "the codex command was not found on this computer".into();
    installable.machine = None;
    installable.stateful = false;
    installable.last_test_ok = None;
    installable.last_test_detail = None;
    installable.last_test_at_ms = None;
    installable.last_test_remedy = None;
    installable.model = None;
    installable.model_choices.clear();
    installable.effort = None;
    installable.effort_choices.clear();
    installable.model_source = "fixed".into();
    installable.installation = Some(crate::protocol::AgentInstallation {
        availability: "auto".into(),
        reason: String::new(),
        method: Some("npm".into()),
        prepared: Some(false),
        candidate_version: None,
        operation: None,
    });
    let rows = vec![
        connected,
        failed,
        installable,
        member("mirasim_codex", "ready"),
        member("mirasim_kimi", "ready"),
        member("mirasim_grok", "missing"),
    ];
    state.subagent_roster = Some(rows.clone());
    state.extagents_rows = Some(rows);
    state.agent_failed.clear();
    state.agent_selected = None;
    state.agent_family_selected = None;
    state.extagents_tab = crate::app::ExtAgentsTab::Agents;
    state.extagents_open = true;
}

/// The Agent Hub scene with a stale agent whose card asks before migrating.
fn stale_agent_scene(state: &mut State) {
    state.demo();
    if let Some(rows) = state.extagents_rows.as_mut() {
        if let Some(row) = rows.iter_mut().find(|row| row.name == "codex") {
            row.enabled = false;
            row.configured = true;
            row.needs_auth = false;
            row.kind = "cli".into();
            row.probe_status = "ready".into();
            row.probe_detail = String::new();
            row.group = "installed".into();
            row.upgrade_to = Some("acp".into());
        }
    }
    state.subagent_roster = state.extagents_rows.clone();
    state.agent_failed.clear();
    state.agent_selected = None;
    state.agent_family_selected = None;
    state.extagents_tab = crate::app::ExtAgentsTab::Agents;
    state.extagents_open = true;
}

/// The bug report scene on its problem page, with one settled turn chosen.
fn export_report_scene(state: &mut State) {
    state.demo();
    state.open_export_flow("report");
    let turns = serde_json::from_value(serde_json::json!([
        {"trace_id":"first","number":1,"start":"2026-05-01T09:15:00Z","input_preview":"Review the change"}
    ]))
    .expect("preview turns");
    state.apply(
        app::Update::ExportTurns {
            title: "Demo".into(),
            turns,
        },
        &mut rune::Tx::default(),
    );
}

/// The benchmark scene with a long transcript: 600 entries over 300 turns.
fn bench_transcript_600_scene(state: &mut State) {
    state.bench_transcript(300);
}

/// The benchmark scene with a long transcript: 2400 entries over 1200 turns.
fn bench_transcript_2400_scene(state: &mut State) {
    state.bench_transcript(1200);
}

/// The benchmark scene with many trajectory entries, blocks and tabs open on
/// the list and the overview blocks.
fn bench_trajectory_1200_scene(state: &mut State) {
    state.demo();
    let rows: Vec<crate::protocol::TrajectoryEntry> = (1..=1200)
        .map(|n| crate::protocol::TrajectoryEntry {
            entry_id: format!("entry-{n}"),
            revision: n as u64,
            sort_key: vec![
                serde_json::json!(format!("2026-12-17T06:{:02}:00Z", n % 60)),
                serde_json::json!(n),
            ],
            kind: "model_call".into(),
            span_name: format!("model.turn.{n}"),
            slot: "main".into(),
            trace_id: "demo-trace".into(),
            span_id: format!("span-{n}"),
            turn_number: Some((n / 10 + 1) as u64),
            origin: "assistant".into(),
            event_time: "2026-12-17T06:00:00Z".into(),
            operation_status: "ok".into(),
            ..Default::default()
        })
        .collect();
    state.trajectory_entries = Some(rows);
    state.trajectory_entries_version += 1;
    state.refresh_trajectory_waterfall_from_entries();
    state.trajectory_selected = Some("entry-1".into());
    let blocks: Vec<crate::protocol::TrajectoryBlockDescriptor> = (1..=240)
        .map(|n| crate::protocol::TrajectoryBlockDescriptor {
            id: format!("block-{n}"),
            renderer: "text".into(),
            availability: "available".into(),
            preview: Some(serde_json::json!(format!("block {n} preview text"))),
            total_items: Some(n as u64),
            ..Default::default()
        })
        .collect();
    if let Some(detail) = state.trajectory_detail.as_mut() {
        detail.entry_id = "entry-1".into();
        detail.entry_revision = 1;
        detail.blocks = blocks;
    }
    state.trajectory_blocks.clear();
    state.trajectory_block_cursors.clear();
    state.trajectory_block_meta.clear();
    state.trajectory_tabs.clear();
    state.trajectory_json_folds.clear();
    state.trajectory_json_shown.clear();
    state.trajectory_detail_version += 1;
    state.open_trajectory();
}

/// The benchmark scene with one large message list: 400 outline rows, all
/// folded until the reader opens one, so the list can be windowed.
fn bench_block_400_scene(state: &mut State) {
    state.demo();
    if let Some(detail) = state.trajectory_detail.as_mut() {
        detail.entry_id = "entry-1".into();
        detail.entry_revision = 3;
        detail.blocks = vec![
            crate::protocol::TrajectoryBlockDescriptor {
                id: "messages".into(),
                renderer: "messages".into(),
                availability: "available".into(),
                preview: None,
                total_items: Some(400),
                ..Default::default()
            },
            crate::protocol::TrajectoryBlockDescriptor {
                id: "outline".into(),
                renderer: "items".into(),
                availability: "available".into(),
                ..Default::default()
            },
        ];
    }
    if let Some(entry) = state
        .trajectory_entries
        .as_mut()
        .and_then(|entries| entries.first_mut())
    {
        entry.meta.remove("delta");
    }
    state.trajectory_outline = Some(crate::app::trajectory::OutlineRecord {
        entry_id: "entry-1".into(),
        revision: 3,
        epoch: "demo-epoch".into(),
        items: (0..400)
            .map(|index| crate::app::trajectory::OutlineItem {
                index,
                role: if index % 2 == 0 { "user" } else { "assistant" }.into(),
                bytes: Some(200),
                chars: None,
                preview: format!(
                    "Message {index} in a large trajectory block: the release checklist item was recorded so the reader can inspect its payload in full."
                ),
                partial: false,
                missing: false,
                cursor: format!("c{index}"),
            })
            .collect(),
        total: Some(400),
        next_cursor: None,
        loading: false,
        done: true,
        fault: None,
    });
    state.trajectory_messages = None;
    state.trajectory_blocks.clear();
    state.trajectory_block_cursors.clear();
    state.trajectory_block_meta.clear();
    state.trajectory_tabs.clear();
    state
        .trajectory_tabs
        .insert("entry-1".into(), "messages".into());
    state.trajectory_json_folds.clear();
    state.trajectory_json_shown.clear();
    state.trajectory_detail_version += 1;
    state.trajectory_selected = Some("entry-1".into());
    state.trajectory_details_open = true;
    state.open_trajectory();
}

/// The benchmark scene with a long single-agent waterfall of 1200 turns.
fn bench_waterfall_1200_scene(state: &mut State) {
    state.demo();
    let time = |seconds: u64| -> String {
        let total = 6 * 3600 + seconds;
        format!(
            "2026-12-17T{:02}:{:02}:{:02}Z",
            total / 3600,
            (total % 3600) / 60,
            total % 60
        )
    };
    let rows: Vec<crate::protocol::TrajectoryEntry> = (1..=1200)
        .map(|n| {
            let start = (n * 2) as u64;
            crate::protocol::TrajectoryEntry {
                entry_id: format!("entry-{n}"),
                revision: n as u64,
                sort_key: vec![serde_json::json!(time(start)), serde_json::json!(n)],
                kind: "llm.output".into(),
                span_name: "llm.call".into(),
                slot: "llm.output".into(),
                trace_id: "demo-trace".into(),
                span_id: format!("span-{n}"),
                turn_span_id: Some(format!("T{n}")),
                turn_number: Some(n as u64),
                origin: "main".into(),
                event_time: time(start),
                preview: Some(format!("Step {n}")),
                operation_status: "ok".into(),
                operation_start: Some(time(start)),
                operation_end: Some(time(start + 1)),
                ..Default::default()
            }
        })
        .collect();
    state.trajectory_entries = Some(rows);
    state.trajectory_entries_version += 1;
    state.trajectory_selected = Some("entry-1".into());
    if let Some(detail) = state.trajectory_detail.as_mut() {
        detail.entry_revision = 1;
    }
    state.refresh_trajectory_waterfall_from_entries();
    state.open_trajectory();
}

fn knowledge_scene(state: &mut State) {
    state.demo();
    state.open_knowledge();
    let bases = state.knowledge_bases.as_mut().unwrap();
    let mut archive = bases[0].clone();
    archive.id = "research".into();
    archive.name = "Research".into();
    archive.description = "Papers, experiments and design decisions.".into();
    archive.starred = true;
    archive.created_at = "2026-12-14".into();
    bases.push(archive);
    bases.push(
        serde_json::from_value(serde_json::json!({
            "id":"empty","name":"Inbox","pinned":true,"created_at":"2026-12-05",
            "smart_chunking":false, "chunk_size":512,"chunk_overlap":24,
        }))
        .unwrap(),
    );
    state.models=Some(serde_json::from_value(serde_json::json!({
        "model":"","provider":"","providers":[
            {"slug":"local","name":"Local","authenticated":true,"models":["embed","chat"],"model_labels":{"embed":{"label":"Local vector","kind":"embedding"}}},
            {"slug":"remote","name":"Remote","authenticated":true,"models":["embed"],"model_labels":{"embed":{"label":"Remote vector","kind":"embedding"}}},
        ]
    })).unwrap());
}

fn knowledge_document_scene(state: &mut State) {
    knowledge_scene(state);
    state.select_knowledge_base("demo");
    state.open_knowledge_chunks("doc-1");
    state.chunk_panel.target = Some(0);
}

fn skills_scene(state: &mut State) {
    state.demo();
    state.open_skills();
}

fn skills_hub_scene(state: &mut State) {
    state.demo();
    state.open_skills();
    state.set_skills_tab(crate::app::SkillsTab::Skills);
    state.set_skills_view(crate::app::SkillsView::Hub);
}

fn skills_hub_project_scene(state: &mut State) {
    state.demo();
    state.open_skills();
    state.select_project_dir(Some("/work/raven".into()));
    state.set_skills_view(crate::app::SkillsView::Hub);
}

fn skills_tools_scene(state: &mut State) {
    state.demo();
    state.open_skills();
    state.set_skills_tab(crate::app::SkillsTab::Tools);
}

fn skills_mcp_scene(state: &mut State) {
    state.demo();
    state.open_skills();
    state.set_skills_tab(crate::app::SkillsTab::Mcp);
}

fn skills_plugins_scene(state: &mut State) {
    state.demo();
    state.open_skills();
    state.set_skills_tab(crate::app::SkillsTab::Plugins);
}

fn app_spec(init: fn() -> State) -> AppSpec<State> {
    AppSpec {
        families: (view::theme::SANS, view::theme::MONO),
        min_size: Some((700.0, 510.0)),
        scenes: &[
            ("demo", State::demo),
            ("knowledge", knowledge_scene),
            ("knowledge-document", knowledge_document_scene),
            ("clarify-batch", clarify_batch_scene),
            ("agent-hub", agent_hub_scene),
            ("agent-stale", stale_agent_scene),
            ("skills", skills_scene),
            ("skills-hub", skills_hub_scene),
            ("skills-hub-project", skills_hub_project_scene),
            ("skills-tools", skills_tools_scene),
            ("skills-mcp", skills_mcp_scene),
            ("skills-plugins", skills_plugins_scene),
            ("memory-cloud", memory_cloud_scene),
            ("memory-everme", memory_everme_scene),
            ("memory-note", memory_note_scene),
            ("memory-error", memory_error_scene),
            ("memory-store", memory_store_scene),
            ("memory-everme-ready", memory_everme_ready_scene),
            ("tasks-sessions", tasks_sessions_scene),
            ("tasks-no-questions", tasks_no_questions_scene),
            ("memory-everme-empty", memory_everme_empty_scene),
            ("memory-everme-session", memory_everme_session_scene),
            (
                "memory-everme-session-page",
                memory_everme_session_page_scene,
            ),
            ("memory-profile", memory_profile_scene),
            ("memory-switching", memory_switching_scene),
            ("trajectory-paged", trajectory_paged_scene),
            ("trajectory-fault", trajectory_fault_scene),
            ("trajectory-long", trajectory_long_scene),
            ("trajectory-relations", trajectory_relations_scene),
            ("trajectory-waterfall", trajectory_waterfall_scene),
            ("trajectory-waterfall-long", trajectory_waterfall_long_scene),
            ("import-running", import_running_scene),
            ("import-paused", import_paused_scene),
            ("import-finished", import_finished_scene),
            ("import-duplicate", import_duplicate_scene),
            ("export", export_scene),
            ("export-report", export_report_scene),
            ("export-working", export_working_scene),
            ("onboard", onboard_scene),
            ("onboard-azure", onboard_azure_scene),
            ("onboard-full", onboard_full_scene),
            ("browser", browser_scene),
            ("dag", dag_scene),
            ("desk", desk_scene),
            ("session-restore", session_restore_scene),
            ("session-restore-dag", session_restore_dag_scene),
            ("web-connections", web_connections_scene),
            ("preview-window", preview_window_scene),
            ("trajectory", trajectory_scene),
            ("draft", draft_scene),
            ("live-row", live_row_scene),
            ("bench-transcript-600", bench_transcript_600_scene),
            ("bench-transcript-2400", bench_transcript_2400_scene),
            ("bench-trajectory-1200", bench_trajectory_1200_scene),
            ("bench-block-400", bench_block_400_scene),
            ("bench-waterfall-1200", bench_waterfall_1200_scene),
        ],
        poll: Some(poll),
        on_key: Some(global_key),
        setup: Some(setup_assets),
        ..AppSpec::new("Raven Rune", (1060.0, 730.0), init, view::build)
    }
}

fn setup_assets(state: &mut State, waker: rune::Waker) {
    state.images = Some(rune::ImageCache::new(waker));
}

fn init_state() -> State {
    let mut state = State::default();
    state.adopt_prefs(rune::prefs::Prefs::open(crate::app::PREFS_APP_ID));
    state
}

pub fn spec() -> AppSpec<State> {
    app_spec(init_state)
}

/// The same app from clean defaults: a headless script never depends on the
/// choices a reader made in another run.
pub fn headless_spec() -> AppSpec<State> {
    #[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
    crate::persist::clear_session_storage();
    app_spec(State::default)
}

#[cfg(target_arch = "wasm32")]
#[wasm_bindgen::prelude::wasm_bindgen(start)]
pub fn start() {
    let route = gateway_web::requested_route();
    let app = rune::App::new(app_spec(init_state))
        .init(move || {
            let mut state = init_state();
            if let Some(route) = route {
                state.show_web_route(route);
            }
            state
        })
        .app_id(crate::app::PREFS_APP_ID);
    let handle = app.handle();
    app.on_ready(move |_| {
        let worker = handle.clone();
        handle.update(move |state, _tx| {
            if state.commands.is_some() {
                return;
            }
            let (send, actions) = tokio::sync::mpsc::unbounded_channel();
            let page_worker = worker.clone();
            wasm_bindgen_futures::spawn_local(async move {
                let update =
                    move |event| page_worker.update(move |state, tx| state.apply(event, tx));
                gateway_web::watch_page(update).await;
            });
            wasm_bindgen_futures::spawn_local(async move {
                let update = move |event| worker.update(move |state, tx| state.apply(event, tx));
                gateway_web::run(actions, update).await;
            });
            state.commands = Some(send);
        });
    })
    .run();
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_window_uses_system_fonts_with_monospace_fallbacks() {
        let spec = crate::spec();
        assert!(spec.fonts.is_empty());
        assert!(
            spec.families
                .0
                .starts_with("-apple-system, BlinkMacSystemFont")
        );
        assert!(spec.families.0.ends_with("sans-serif"));
        assert!(spec.families.1.starts_with("ui-monospace,"));
        assert!(spec.families.1.ends_with(", monospace"));
    }
}
