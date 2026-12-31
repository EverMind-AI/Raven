//! Exercise the Rune worker against a scripted Gateway on the wire.

use super::*;
use std::cell::RefCell;

struct TestWire {
    sent: mpsc::UnboundedSender<Value>,
    replies: mpsc::UnboundedReceiver<Value>,
}

impl Wire for TestWire {
    async fn send_text(&mut self, text: String) -> Result<()> {
        self.sent
            .send(serde_json::from_str(&text).unwrap())
            .unwrap();
        Ok(())
    }

    async fn recv_message(&mut self) -> Result<WireMessage> {
        Ok(WireMessage::Text(
            self.replies.recv().await.unwrap().to_string(),
        ))
    }
}

struct Gateway {
    requests: mpsc::UnboundedReceiver<Value>,
    replies: mpsc::UnboundedSender<Value>,
}

impl Gateway {
    async fn request(&mut self, method: &str, params: Value) -> Value {
        let frame = self.requests.recv().await.expect("missing RPC");
        assert_eq!(frame["method"], method);
        assert_eq!(frame["params"], params);
        frame["id"].clone()
    }

    fn answer(&self, id: Value, result: Value) {
        self.replies
            .send(json!({"jsonrpc": "2.0", "id": id, "result": result}))
            .unwrap();
    }
}

async fn run_action(action: Action, script: impl AsyncFnOnce(Gateway)) -> Vec<Update> {
    let (sent, requests) = mpsc::unbounded_channel();
    let (replies, incoming) = mpsc::unbounded_channel();
    let updates = RefCell::new(Vec::new());
    let mut client = Client {
        rpc: Rpc::new(TestWire {
            sent,
            replies: incoming,
        }),
        current: &mut Some(Session::new("s1".into(), "One")),
        subscription: None,
        notify: &|update| updates.borrow_mut().push(update),
        ready: true,
        last_import: None,
        origin: String::new(),
        include_completed: false,
    };
    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        tokio::join!(client.act(action), script(Gateway { requests, replies }))
            .0
            .unwrap();
    })
    .await
    .unwrap();
    updates.into_inner()
}

#[tokio::test]
async fn workspace_and_download_failures_stay_with_the_request_in_chinese() {
    crate::i18n::set_language("zh");
    let picture = run_action(
        Action::ReadImage {
            path: "a.png".into(),
            session: None,
        },
        async |_| {},
    )
    .await;
    let page = run_action(
        Action::ReadFilePage {
            path: "a.pdf".into(),
            page: 1,
            session: None,
        },
        async |_| {},
    )
    .await;
    let download = run_action(
        Action::DownloadFile {
            url: "/export".into(),
            file_name: "a.tgz".into(),
        },
        async |_| {},
    )
    .await;
    let open = run_action(
        Action::OpenFile {
            path: "a.md".into(),
            app: None,
        },
        async |mut gateway| {
            let id = gateway
                .request("fs.open", json!({"path": "a.md", "session": "s1"}))
                .await;
            gateway
                .replies
                .send(json!({"jsonrpc": "2.0", "id": id,
                "error": {"code": -32602, "data": {"detail": "ENOENT"}}}))
                .unwrap();
        },
    )
    .await;
    let broken = crate::i18n::shared("gui.ws.img_broken").unwrap();
    let failed = crate::i18n::shared("gui.ws.render_failed").unwrap();
    let refused = crate::i18n::shared_fill("gui.ws.open_fail", &[("err", "ENOENT")]);
    let unsupported = crate::i18n::tr("Downloads are not supported on this transport.");
    crate::i18n::set_language("en");
    for text in [&broken, &failed, &refused, &unsupported] {
        assert!(!text.is_ascii(), "{text}");
    }
    assert!(matches!(picture.as_slice(), [Update::WorkspaceImage {
        image: None, error: Some(detail), ..
    }] if detail == &broken));
    assert!(matches!(page.as_slice(), [Update::WorkspacePage {
        image: None, error: Some(detail), gone: false, ..
    }] if detail == &failed));
    assert!(
        matches!(download.as_slice(), [Update::DownloadFailed(detail)] if detail == &unsupported)
    );
    assert!(matches!(open.as_slice(), [Update::WorkspaceNotice(message)] if message == &refused));
}

#[test]
fn workspace_preview_errors_distinguish_missing_forbidden_and_oversized_files() {
    for (status, key) in [
        (403, "gui.ws.file_denied"),
        (404, "gui.ws.file_gone"),
        (413, "gui.ws.file_big"),
        (500, "gui.ws.img_broken"),
    ] {
        assert_eq!(
            Failure::picture(Some(status)).message(),
            crate::i18n::shared(key).unwrap()
        );
    }
    let missing = PreviewPage::refused(404, None, "not found");
    assert!(missing.gone && missing.error.is_none());
    let failed = PreviewPage::refused(502, Some(2), " ");
    assert_eq!(failed.pages, Some(2));
    assert_eq!(failed.error.as_deref(), Some("HTTP 502"));
    assert_eq!(
        PreviewPage::refused(500, None, " LibreOffice ")
            .error
            .as_deref(),
        Some("LibreOffice")
    );
    assert_eq!(
        PreviewPage::decode(None, b"invalid").error,
        crate::i18n::shared("gui.ws.render_failed")
    );
}

fn stop(session: &str, task_epoch: Option<u64>) -> Action {
    Action::InterruptDag {
        session_key: session.into(),
        run_id: "run-1".into(),
        task_epoch,
    }
}

#[tokio::test]
async fn stopping_a_task_refreshes_the_same_task_list() {
    let updates = run_action(stop("s1", Some(7)), async |mut gateway| {
        let id = gateway
            .request(
                "subagent.interrupt",
                json!({"session_key":"s1","subagent_id":"run-1"}),
            )
            .await;
        gateway.answer(id, json!({"found":true}));
        let id = gateway
            .request("tasks.list", json!({"session_key":"s1"}))
            .await;
        gateway.answer(id, json!({"tasks":[]}));
    })
    .await;
    assert!(matches!(
        updates.as_slice(),
        [
            Update::TaskStopped { found: true, .. },
            Update::Tasks { epoch: 7, .. }
        ]
    ));
}

#[tokio::test]
async fn a_finished_run_is_not_reported_as_interrupted() {
    let updates = run_action(stop("s1", None), async |mut gateway| {
        let id = gateway
            .request(
                "subagent.interrupt",
                json!({"session_key":"s1","subagent_id":"run-1"}),
            )
            .await;
        gateway.answer(id, json!({"found":false}));
        let list = gateway
            .request("tasks.list", json!({"session_key":"s1","kind":"dag"}))
            .await;
        gateway.answer(
            list,
            json!({"tasks":[{"id":"run-1","kind":"dag","status":"completed"}]}),
        );
        let id = gateway
            .request("dag.get", json!({"session_key":"s1","run_id":"run-1"}))
            .await;
        gateway.answer(id, json!({"run":{"run_id":"run-1","finalized":true}}));
    })
    .await;
    assert!(
        matches!(updates.as_slice(), [Update::DagStopped { run_id, found: false, .. }, Update::DagRuns { runs: _, .. }, Update::DagSnapshot { snapshot: run, .. }]
        if run_id == "run-1" && run.finalized)
    );
}

#[tokio::test]
async fn a_cleaned_run_snapshot_failure_is_reported_for_the_session() {
    let updates = run_action(
        Action::LoadDag {
            run_id: "gone".into(),
        },
        async |mut gateway| {
            let id = gateway
                .request("dag.get", json!({"run_id":"gone","session_key":"s1"}))
                .await;
            gateway
                .replies
                .send(json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "error": {
                        "code": -32603,
                        "message": "Internal error",
                        "data": {"detail": "That run is gone."}
                    }
                }))
                .unwrap();
        },
    )
    .await;
    assert!(matches!(
        updates.as_slice(),
        [Update::DagSnapshotFailed { session, run_id, message }]
            if session == "s1" && run_id == "gone" && message == "That run is gone."
    ));
}

#[tokio::test]
async fn a_session_switch_invalidates_a_queued_stop() {
    let updates = run_action(stop("other", None), async |_| {}).await;
    assert!(matches!(updates.as_slice(), [Update::Failed(_)]));
}

#[tokio::test]
async fn stop_reaches_the_gateway_before_the_test_finishes() {
    for verdict_first in [true, false] {
        let (stop, cancel) = oneshot::channel();
        let action = Action::TestAgent {
            name: "agent".into(),
            source: "preset".into(),
            cancel,
        };
        let updates = run_action(action, async move |mut gateway| {
            let test = gateway
                .request("subagents.test", json!({"name":"agent","source":"preset"}))
                .await;
            stop.send(()).unwrap();
            let stop = gateway
                .request("subagents.test_cancel", json!({"name":"agent"}))
                .await;
            assert_ne!(test, stop);
            let verdict = json!({"ok":false,"cancelled":true,"detail":"test cancelled"});
            let ack = json!({"cancelled":true});
            if verdict_first {
                gateway.answer(test, verdict);
                gateway.answer(stop, ack);
            } else {
                gateway.answer(stop, ack);
                gateway.answer(test, verdict);
            }
            let list = gateway
                .request("subagents.list", json!({"probe":false}))
                .await;
            gateway.answer(list, json!({"rows":[]}));
        })
        .await;
        assert!(
            matches!(updates.as_slice(), [Update::AgentTested { cancelled: true, detail, .. }, Update::ExtAgents { .. }] if detail == "test cancelled")
        );
    }
}

#[tokio::test]
async fn a_test_seen_on_the_roster_may_have_already_finished() {
    let updates = run_action(
        Action::CancelAgentTest {
            name: "agent".into(),
        },
        async |mut gateway| {
            let id = gateway
                .request("subagents.test_cancel", json!({"name":"agent"}))
                .await;
            gateway.answer(id, json!({"cancelled":false}));
            let list = gateway
                .request("subagents.list", json!({"probe":false}))
                .await;
            gateway.answer(list, json!({"rows":[]}));
        },
    )
    .await;
    assert!(matches!(
        updates.as_slice(),
        [
            Update::AgentTestCancelled {
                result: Ok(false),
                ..
            },
            Update::ExtAgents { .. }
        ]
    ));
}

#[tokio::test]
async fn an_explicit_menu_refresh_sends_the_agent_source_and_reads_both_menus() {
    let action = Action::RefreshAgentModels {
        name: "agent".into(),
        source: "config",
        force: true,
    };
    let updates = run_action(action, async |mut gateway| {
        let id = gateway
            .request(
                "subagents.refresh_models",
                json!({"name":"agent","source":"config","force":true}),
            )
            .await;
        gateway.answer(
            id,
            json!({"ok":true,"models":[{"value":"new"}],"effort_choices":[{"value":"high"}]}),
        );
    })
    .await;
    assert!(
        matches!(updates.as_slice(), [Update::AgentModels { result: Ok(menu), .. }]
        if menu.models[0].value == "new" && menu.effort_choices[0].value == "high")
    );
}

#[tokio::test]
async fn a_build_check_preserves_the_gateway_readiness_reason() {
    let updates = run_action(
        Action::BuildAgent {
            name: "local".into(),
        },
        async |mut gateway| {
            let id = gateway
                .request("subagents.build", json!({"name":"local"}))
                .await;
            gateway.answer(id, json!({"building":false,"detail":"missing wheel"}));
        },
    )
    .await;
    assert!(
        matches!(updates.as_slice(), [Update::AgentBuildChecked { result: Ok(reply), .. }]
        if !reply.building && reply.detail == "missing wheel")
    );
}

#[tokio::test]
async fn a_test_stopped_while_queued_never_spends_a_prompt() {
    let (stop, cancel) = oneshot::channel();
    stop.send(()).unwrap();
    let action = Action::TestAgent {
        name: "agent".into(),
        source: "config".into(),
        cancel,
    };
    let updates = run_action(action, async |mut gateway| {
        let list = gateway
            .request("subagents.list", json!({"probe":false}))
            .await;
        gateway.answer(list, json!({"rows":[]}));
    })
    .await;
    assert!(matches!(
        updates[0],
        Update::AgentTested {
            cancelled: true,
            ..
        }
    ));
}

#[tokio::test]
async fn an_agent_probe_does_not_hold_back_the_active_subscription() {
    let (sent, requests) = mpsc::unbounded_channel();
    let (replies, incoming) = mpsc::unbounded_channel();
    let (updates, mut observed) = mpsc::unbounded_channel();
    let notify = |update| updates.send(update).unwrap();
    let mut client = Client {
        rpc: Rpc::new(TestWire {
            sent,
            replies: incoming,
        }),
        current: &mut Some(Session::new("s1".into(), "One")),
        subscription: Some("current".into()),
        notify: &notify,
        ready: true,
        last_import: None,
        origin: String::new(),
        include_completed: false,
    };
    let mut gateway = Gateway { requests, replies };
    let script = async {
        let id = gateway
            .request("subagents.list", json!({"probe":true}))
            .await;
        for (sub, name) in [("old", "stale"), ("current", "live")] {
            gateway
                .replies
                .send(json!({
                    "jsonrpc":"2.0","method":"event","params":{"subscription_id":sub,
                    "event":{"type":"cron.delivered","payload":{"name":name}}}
                }))
                .unwrap();
        }
        assert!(
            matches!(observed.recv().await, Some(Update::SessionEvent{session,event:crate::protocol::TurnEvent::CronDelivered{name}}) if name=="live" && session=="s1")
        );
        gateway.answer(id, json!({"rows":[]}));
    };
    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        tokio::join!(client.act(Action::LoadExtAgents), script)
            .0
            .unwrap();
    })
    .await
    .unwrap();
    assert!(matches!(observed.try_recv(), Ok(Update::ExtAgents { .. })));
}

#[tokio::test]
async fn a_renamed_session_is_read_without_writing_a_fallback_title() {
    let updates = run_action(
        Action::ReadSessionTitle {
            session: "s1".into(),
        },
        async |mut gateway| {
            let id = gateway
                .request("session.title", json!({"session_id":"s1"}))
                .await;
            gateway.answer(id, json!({"title":"A better title","session_key":"s1"}));
        },
    )
    .await;
    assert!(
        matches!(updates.as_slice(),[Update::Event(crate::protocol::TurnEvent::Named{session_id,title})] if session_id=="s1"&&title=="A better title")
    );
}

#[tokio::test]
async fn switching_reuses_the_subscription_and_routes_frames_received_during_a_call() {
    let (sent, requests) = mpsc::unbounded_channel();
    let (replies, incoming) = mpsc::unbounded_channel();
    let updates = RefCell::new(Vec::new());
    let mut client = Client {
        rpc: Rpc::new(TestWire {
            sent,
            replies: incoming,
        }),
        current: &mut Some(Session::new("a".into(), "A")),
        subscription: Some("stream-a".into()),
        notify: &|update| updates.borrow_mut().push(update),
        ready: true,
        last_import: None,
        origin: String::new(),
        include_completed: false,
    };
    let mut gateway = Gateway { requests, replies };
    let script = async {
        let id = gateway
            .request("session.resume", json!({"session_id":"b"}))
            .await;
        gateway.answer(id, json!({"session_id":"b"}));
        let id = gateway
            .request("turn.subscribe", json!({"session_key":"b"}))
            .await;
        gateway.answer(id, json!({"subscription_id":"stream-b","running":false}));
        for method in ["approval.pending", "credential.pending"] {
            let id = gateway.request(method, json!({"session_id":"b"})).await;
            gateway.answer(id, json!({"requests":[]}));
        }
        let id = gateway
            .request("subagents.list", json!({"probe":true}))
            .await;
        for sub in ["unrelated", "stream-a", "stream-b"] {
            gateway
                .replies
                .send(json!({"method":"event","params":{
                    "subscription_id":sub,"event":{"type":"token.delta","payload":{"text":sub}}
                }}))
                .unwrap();
        }
        gateway.answer(id, json!({"rows":[]}));
        let id = gateway
            .request("session.archive", json!({"session_id":"b","archived":true}))
            .await;
        gateway.answer(
            id,
            json!({"archived": true, "session_key": "b", "pending": false}),
        );
        let id = gateway
            .request("turn.unsubscribe", json!({"subscription_id":"stream-b"}))
            .await;
        gateway.answer(id, json!({"unsubscribed":true}));
    };
    let drive = async {
        client
            .act(Action::Open(Session::new("b".into(), "B")))
            .await
            .unwrap();
        client.act(Action::LoadExtAgents).await.unwrap();
        client
            .act(Action::ResumeCached(Session::new("a".into(), "A")))
            .await
            .unwrap();
        assert_eq!(client.subscription.as_deref(), Some("stream-a"));
        client
            .act(Action::ArchiveSession {
                session: "b".into(),
            })
            .await
            .unwrap();
        assert!(client.rpc.background.is_empty());
    };
    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        tokio::join!(drive, script);
    })
    .await
    .unwrap();
    let owners: Vec<_> = updates
        .into_inner()
        .into_iter()
        .filter_map(|update| match update {
            Update::SessionEvent {
                session,
                event: crate::protocol::TurnEvent::Token { text, .. },
            } => Some((session, text)),
            _ => None,
        })
        .collect();
    assert_eq!(
        owners,
        [
            ("a".into(), "stream-a".into()),
            ("b".into(), "stream-b".into())
        ]
    );
}

#[tokio::test]
async fn the_oldest_parked_subscription_is_released_at_capacity() {
    let (sent, requests) = mpsc::unbounded_channel();
    let (replies, incoming) = mpsc::unbounded_channel();
    let mut gateway = Gateway { requests, replies };
    let updates = RefCell::new(Vec::new());
    let mut client = Client {
        rpc: Rpc::new(TestWire {
            sent,
            replies: incoming,
        }),
        current: &mut Some(Session::new("current".into(), "current")),
        subscription: Some("active".into()),
        notify: &|update| updates.borrow_mut().push(update),
        ready: true,
        last_import: None,
        origin: String::new(),
        include_completed: false,
    };
    client
        .rpc
        .background
        .extend((0..BACKGROUND_LIMIT).map(|n| (format!("s{n}"), format!("id{n}"))));
    let script = async {
        let id = gateway
            .request("turn.unsubscribe", json!({"subscription_id":"id0"}))
            .await;
        gateway.answer(id, json!({"unsubscribed":true}));
    };
    tokio::join!(client.activate("next", "new".into()), script)
        .0
        .unwrap();
    assert_eq!(client.rpc.background.len(), BACKGROUND_LIMIT);
    assert!(matches!(&updates.borrow()[0],Update::Evicted(id) if id=="s0"));
}

#[tokio::test]
async fn only_manual_rescan_refreshes_the_login_environment() {
    for (action, params) in [
        (Action::LoadExtAgents, json!({"probe":true})),
        (Action::PollExtAgents, json!({"probe":false})),
        (
            Action::RescanExtAgents,
            json!({"probe":true,"refresh_login_env":true}),
        ),
    ] {
        let updates = run_action(action, async move |mut gateway| {
            let id = gateway.request("subagents.list", params).await;
            gateway.answer(id, json!({"rows":[]}));
        })
        .await;
        assert!(matches!(updates.as_slice(), [Update::ExtAgents { .. }]));
    }
}

#[tokio::test]
async fn effort_and_model_writes_are_exclusive_and_reload_the_agents_menu() {
    for (action, params, probe) in [
        (
            Action::SetAgentEffort {
                name: "worker".into(),
                effort: Some("high".into()),
            },
            json!({"name":"worker","effort":"high"}),
            false,
        ),
        (
            Action::SetAgentEffort {
                name: "worker".into(),
                effort: None,
            },
            json!({"name":"worker","clear_effort":true}),
            false,
        ),
        (
            Action::SetAgentModel {
                name: "worker".into(),
                model: Some("m1".into()),
                provider: Some("host".into()),
            },
            json!({"name":"worker","provider":"host","model":"m1"}),
            true,
        ),
        (
            Action::SetAgentModel {
                name: "worker".into(),
                model: None,
                provider: None,
            },
            json!({"name":"worker","clear_model":true}),
            true,
        ),
    ] {
        let updates = run_action(action, async move |mut gateway| {
            let id = gateway.request("subagents.update", params).await;
            gateway.answer(id,json!({"updated":true}));
            let id = gateway.request("subagents.list",json!({"probe":probe})).await;
            gateway.answer(id, json!({"rows":[{"name":"worker","effort":null,"effort_choices":[{"value":"low"}]}]}));
        }).await;
        assert!(
            matches!(updates.as_slice(),[Update::AgentSaved{ok:true,description:None,..},Update::ExtAgents{rows,..}] if rows[0].effort.is_none() && rows[0].effort_choices[0].value=="low")
        );
    }
}

#[tokio::test]
async fn upgrade_rechecks_the_entry_and_only_adds_after_confirmed_removal() {
    for (changed, removed, added) in [
        (true, false, false),
        (false, false, false),
        (false, true, false),
        (false, true, true),
    ] {
        let row = json!({"name":"old","kind":"cli","preset":"tool","configured":true,"description":"Run checks","upgrade_to":"acp","machine":"lab"});
        let upgrade =
            crate::app::AgentUpgrade::from_row(&serde_json::from_value(row.clone()).unwrap())
                .unwrap();
        let updates = run_action(Action::MigrateAgent(upgrade), async move |mut gateway| {
            let id = gateway.request("subagents.list",json!({"probe":false})).await;
            let mut entry = row;
            entry["enabled"] = json!(changed);
            gateway.answer(id,json!({"rows":[entry]}));
            if changed { return; }
            let id = gateway.request("subagents.remove",json!({"name":"old"})).await;
            gateway.answer(id,json!({"removed":removed}));
            if removed {
                let id = gateway.request("subagents.add",json!({"name":"old","preset":"tool","machine":"lab","description":"Run checks"})).await;
                if added {
                    gateway.answer(id,json!({"added":true}));
                } else {
                    gateway.replies.send(json!({"jsonrpc":"2.0","id":id,"error":{"code":-32602,"message":"failed to connect"}})).unwrap();
                }
            }
            let id = gateway.request("subagents.list",json!({"probe":true})).await;
            gateway.answer(id,json!({"rows":[]}));
        }).await;
        assert!(
            matches!(updates.as_slice(),[Update::AgentConnected{ok,detail,..},Update::ExtAgents{..}] if *ok==added && (added || !detail.is_empty()))
        );
    }
}

#[tokio::test]
async fn a_refused_key_never_enables_the_agent() {
    for accepted in [true, false] {
        let action = Action::SaveAgent {
            name: "worker".into(),
            description: None,
            api_key: "test-key".into(),
            connect: true,
        };
        let updates = run_action(action, async move |mut gateway| {
            let id = gateway.request("subagents.update",json!({"name":"worker","api_key":"test-key"})).await;
            if accepted {
                gateway.answer(id,json!({"updated":true}));
                let id = gateway.request("subagents.toggle",json!({"name":"worker","enabled":true})).await;
                gateway.answer(id,json!({"enabled":true}));
            } else {
                gateway.replies.send(json!({"jsonrpc":"2.0","id":id,"error":{"code":-32602,"message":"key refused"}})).unwrap();
            }
            let id = gateway.request("subagents.list",json!({"probe":accepted})).await;
            gateway.answer(id,json!({"rows":[]}));
        }).await;
        assert_eq!(
            matches!(updates[0], Update::AgentToggled { ok: true, .. }),
            accepted
        );
    }
}

#[tokio::test]
async fn document_chunk_reads_distinguish_a_filter_from_a_ranked_search() {
    use crate::app::knowledge::ChunkOp;
    for (page, available, query, params) in [
        (
            2,
            None,
            "",
            json!({"document_id":"d","page":2,"page_size":50}),
        ),
        (
            1,
            Some(false),
            "",
            json!({"document_id":"d","page":1,"page_size":50,"available":false}),
        ),
        (
            1,
            Some(true),
            "term",
            json!({"document_id":"d","page":1,"page_size":50,"query":"term"}),
        ),
    ] {
        let action = Action::KnowledgeChunks {
            epoch: 9,
            document_id: "d".into(),
            op: ChunkOp::Read {
                page,
                available,
                query: query.into(),
            },
        };
        let updates = run_action(action, async move |mut gateway| {
            let id = gateway.request("knowledge.documents.chunks", params).await;
            gateway.answer(id, json!({"chunks":[{"chunk_index":50}],"total":61}));
        })
        .await;
        assert!(
            matches!(updates.as_slice(),[Update::KnowledgeChunks{epoch:9,total:61,chunks,..}] if chunks[0].enabled)
        );
    }
}

#[tokio::test]
async fn a_batch_is_one_call_and_refusal_is_scoped_to_the_panel() {
    use crate::app::knowledge::ChunkOp;
    let ids = vec!["a".into(), "b".into()];
    let updates = run_action(
        Action::KnowledgeChunks {
            document_id: "d".into(),
            epoch: 3,
            op: ChunkOp::Switch {
                ids: ids.clone(),
                enabled: false,
            },
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "knowledge.chunks.switch",
                    json!({"document_id":"d","chunk_ids":["a","b"],"enabled":false}),
                )
                .await;
            gateway.answer(id, json!({"changed":2}));
        },
    )
    .await;
    assert!(matches!(
        updates.as_slice(),
        [Update::ChunksChanged {
            epoch: 3,
            count: None,
            ..
        }]
    ));
    let updates=run_action(Action::KnowledgeChunks{document_id:"d".into(),epoch:4,op:ChunkOp::Delete(ids)},async |mut gateway|{
        let id=gateway.request("knowledge.chunks.delete",json!({"document_id":"d","chunk_ids":["a","b"]})).await;
        gateway.replies.send(json!({"jsonrpc":"2.0","id":id,"error":{"code":-32602,"message":"unknown document"}})).unwrap();
    }).await;
    assert!(matches!(
        updates.as_slice(),
        [Update::ChunkFailed { epoch: 4, .. }]
    ));
}

#[tokio::test]
async fn changing_an_empty_bases_model_indexes_only_pending_documents() {
    let action = Action::SaveKnowledgeSettings {
        smart_chunking: false,
        rename: true,
        base_id: "b".into(),
        name: "Notes".into(),
        description: String::new(),
        embedding: Some(("vendor".into(), "embed".into())),
        top_k: 6,
        chunk_size: 512,
        chunk_overlap: 20,
        separator: ".".into(),
        table_context_size: 0,
        image_context_size: 0,
    };
    let updates=run_action(action,async |mut gateway|{
        let id=gateway.request("knowledge.bases.rename",json!({"base_id":"b","name":"Notes","description":""})).await;
        gateway.answer(id,json!({}));
        let id=gateway.request("knowledge.bases.settings",json!({"base_id":"b","embedding_provider":"vendor","embedding_model":"embed","smart_chunking":false,"top_k":6,"chunk_size":512,"chunk_overlap":20,"separator":".","table_context_size":0,"image_context_size":0})).await;
        gateway.answer(id,json!({}));
        let id=gateway.request("knowledge.documents.list",json!({"base_id":"b"})).await;
        gateway.answer(id,json!({"documents":[{"id":"a","status":"indexed"},{"id":"d","status":"pending"}]}));
        let id=gateway.request("knowledge.documents.index",json!({"document_id":"d"})).await;
        gateway.answer(id,json!({}));
        for method in ["knowledge.documents.list","knowledge.bases.list","knowledge.folders.list"] {
            let params=if method=="knowledge.bases.list" {json!({})}else{json!({"base_id":"b"})};
            let id=gateway.request(method,params).await;
            gateway.answer(id,json!({}));
        }
    }).await;
    assert!(matches!(
        updates.as_slice(),
        [
            Update::KnowledgeDocs(..),
            Update::KnowledgeBases(_),
            Update::KnowledgeFolders(..)
        ]
    ));
}

async fn run_draft_action(
    action: Action,
    script: impl AsyncFnOnce(Gateway),
) -> (Vec<Update>, Option<Session>, Option<String>) {
    let (sent, requests) = mpsc::unbounded_channel();
    let (replies, incoming) = mpsc::unbounded_channel();
    let updates = RefCell::new(Vec::new());
    let mut current = None;
    let mut client = Client {
        rpc: Rpc::new(TestWire {
            sent,
            replies: incoming,
        }),
        current: &mut current,
        subscription: None,
        notify: &|update| updates.borrow_mut().push(update),
        ready: true,
        last_import: None,
        origin: String::new(),
        include_completed: false,
    };
    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        tokio::join!(client.act(action), script(Gateway { requests, replies }))
            .0
            .unwrap();
    })
    .await
    .unwrap();
    let subscription = client.subscription.clone();
    drop(client);
    (updates.into_inner(), current, subscription)
}

fn first_message(text: &str) -> Action {
    Action::New {
        workdir: None,
        knowledge_bases: Vec::new(),
        model: None,
        tier: None,
        effort: None,
        permission: None,
        text: text.into(),
        media: Vec::new(),
        move_on: None,
    }
}

#[tokio::test]
async fn the_first_message_creates_the_draft_once_and_applies_its_staged_picks() {
    let action = Action::New {
        workdir: Some("/work/notes".into()),
        knowledge_bases: vec!["kb-a".into()],
        model: Some(("m1".into(), "acme".into())),
        tier: Some("high".into()),
        effort: Some("low".into()),
        permission: Some("full".into()),
        text: "hello".into(),
        media: vec!["/tmp/a.txt".into()],
        move_on: Some("g1".into()),
    };
    let (updates, current, subscription) = run_draft_action(action, async |mut gateway| {
        let id = gateway
            .request(
                "session.create",
                json!({"workdir":"/work/notes","knowledge_bases":["kb-a"]}),
            )
            .await;
        gateway.answer(
            id,
            json!({"session_id":"tui:new1","info":{"knowledge_bases":["kb-a"]}}),
        );
        let id = gateway
            .request(
                "config.set",
                json!({"key":"model","value":"m1","provider":"acme","session_id":"tui:new1"}),
            )
            .await;
        gateway.answer(id, json!({"applied":true}));
        let id = gateway
            .request(
                "session.set_mode",
                json!({"session_key":"tui:new1","mode":"high"}),
            )
            .await;
        gateway.answer(id, json!({"mode":"high","availableModes":[]}));
        let id = gateway
            .request(
                "session.set_effort",
                json!({"session_key":"tui:new1","effort":"low"}),
            )
            .await;
        gateway.answer(id, json!({"effort":"low","default":null,"options":[]}));
        let id = gateway
            .request(
                "config.set",
                json!({"key":"permissions.mode","value":"full","scope":"session","session_id":"tui:new1"}),
            )
            .await;
        gateway.answer(id, json!({"applied":true}));
        let id = gateway
            .request("turn.subscribe", json!({"session_key":"tui:new1"}))
            .await;
        gateway.answer(id, json!({"subscription_id":"sub-1","running":false}));
        let id = gateway
            .request("approval.pending", json!({"session_id":"tui:new1"}))
            .await;
        gateway.answer(id, json!({"requests":[]}));
        let id = gateway
            .request("credential.pending", json!({"session_id":"tui:new1"}))
            .await;
        gateway.answer(id, json!({"requests":[]}));
        let id = gateway
            .request(
                "turn.send",
                json!({"session_key":"tui:new1","content":"hello","media":["/tmp/a.txt"],"move_on":"g1"}),
            )
            .await;
        gateway.answer(id, json!({"turn_id":"turn-1","accepted":true}));
    })
    .await;
    assert_eq!(current.as_ref().map(|s| s.id.as_str()), Some("tui:new1"));
    assert_eq!(subscription.as_deref(), Some("sub-1"));
    assert!(matches!(
        updates.as_slice(),
        [Update::Opened { session, knowledge, .. }, Update::Sent { text, turn, .. }]
            if session.id == "tui:new1"
                && knowledge == &vec!["kb-a".to_owned()]
                && text == "hello"
                && turn == "turn-1"
    ));
}

#[tokio::test]
async fn a_refused_create_leaves_no_session_and_no_subscription() {
    let (updates, current, subscription) =
        run_draft_action(first_message("hello"), async |mut gateway| {
            let id = gateway.request("session.create", json!({})).await;
            gateway
                .replies
                .send(json!({
                    "jsonrpc":"2.0","id":id,
                    "error":{"code":-32602,"data":{"detail":"bad folder"}}
                }))
                .unwrap();
        })
        .await;
    assert!(matches!(
        updates.as_slice(),
        [Update::Failed(message)] if message == "bad folder"
    ));
    assert!(current.is_none());
    assert!(subscription.is_none());
}

#[tokio::test]
async fn a_refused_first_turn_is_retried_on_the_created_session_once() {
    let (sent, requests) = mpsc::unbounded_channel();
    let (replies, incoming) = mpsc::unbounded_channel();
    let updates = RefCell::new(Vec::new());
    let mut current = None;
    let mut client = Client {
        rpc: Rpc::new(TestWire {
            sent,
            replies: incoming,
        }),
        current: &mut current,
        subscription: None,
        notify: &|update| updates.borrow_mut().push(update),
        ready: true,
        last_import: None,
        origin: String::new(),
        include_completed: false,
    };
    let mut gateway = Gateway { requests, replies };
    let script = async {
        let id = gateway.request("session.create", json!({})).await;
        gateway.answer(id, json!({"session_id":"tui:new1"}));
        let id = gateway
            .request("turn.subscribe", json!({"session_key":"tui:new1"}))
            .await;
        gateway.answer(id, json!({"subscription_id":"sub-1","running":false}));
        let id = gateway
            .request("approval.pending", json!({"session_id":"tui:new1"}))
            .await;
        gateway.answer(id, json!({"requests":[]}));
        let id = gateway
            .request("credential.pending", json!({"session_id":"tui:new1"}))
            .await;
        gateway.answer(id, json!({"requests":[]}));
        let id = gateway
            .request(
                "turn.send",
                json!({"session_key":"tui:new1","content":"hello"}),
            )
            .await;
        gateway
            .replies
            .send(json!({
                "jsonrpc":"2.0","id":id,
                "error":{"code":-32602,"data":{"detail":"busy"}}
            }))
            .unwrap();
        let id = gateway
            .request(
                "turn.send",
                json!({"session_key":"tui:new1","content":"hello"}),
            )
            .await;
        gateway.answer(id, json!({"turn_id":"turn-1","accepted":true}));
    };
    let drive = async {
        client.act(first_message("hello")).await.unwrap();
        assert_eq!(
            client.current.as_ref().map(|s| s.id.as_str()),
            Some("tui:new1")
        );
        client
            .act(Action::Send {
                session: "tui:new1".into(),
                text: "hello".into(),
                media: Vec::new(),
                inject: false,
                move_on: None,
            })
            .await
            .unwrap();
    };
    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        tokio::join!(drive, script);
    })
    .await
    .unwrap();
    let updates = updates.into_inner();
    assert!(matches!(
        updates.as_slice(),
        [
            Update::Opened { .. },
            Update::Failed(message),
            Update::Sent { .. }
        ] if message == "busy"
    ));
}

#[tokio::test]
async fn a_draft_reads_default_mode_and_effort_for_its_model() {
    let (updates, _, _) = run_draft_action(
        Action::LoadSessionOptions {
            model: Some("m1".into()),
        },
        async |mut gateway| {
            let id = gateway.request("session.set_mode", json!({})).await;
            gateway.answer(
                id,
                json!({"mode":"high","availableModes":[{"id":"high","name":"Standard"}]}),
            );
            let id = gateway
                .request("session.set_effort", json!({"session_key":"","model":"m1"}))
                .await;
            gateway.answer(
                id,
                json!({"effort":null,"default":"high","options":["low","high"]}),
            );
        },
    )
    .await;
    assert!(matches!(
        updates.as_slice(),
        [
            Update::Tier { mode: Some(mode), options },
            Update::Effort { default_effort: Some(default_effort), options: effort_options, .. }
        ] if mode == "high"
            && options.len() == 1
            && default_effort == "high"
            && effort_options == &vec!["low".to_owned(), "high".to_owned()]
    ));
}

#[tokio::test]
async fn html_preview_only_reads_the_selected_workspace_file() {
    let path = "/work/report.html";
    let content = r#"<img src="https://example.invalid/image"><script>ignored()</script>"#;
    let updates =
        run_action(
            Action::ReadFile {
                path: path.into(),
                session: None,
                request: 9,
            },
            async |mut gateway| {
                let id = gateway.request(
                "fs.read",
                json!({"path": path, "session": "s1", "max_bytes": crate::app::MAX_VIEW_BYTES}),
            ).await;
                gateway.answer(id, json!({"content": content}));
            },
        )
        .await;
    assert!(matches!(updates.as_slice(),
        [Update::WorkspaceFile { request: 9, reply: Some(reply) }] if reply.content == content));
}

#[tokio::test]
async fn a_refused_permission_write_sends_no_first_turn() {
    for rejected in [false, true] {
        let action = Action::New {
            workdir: None,
            knowledge_bases: Vec::new(),
            model: None,
            tier: None,
            effort: None,
            permission: Some("full".into()),
            text: "hello".into(),
            media: Vec::new(),
            move_on: None,
        };
        let (updates, current, subscription) = run_draft_action(action, async move |mut gateway| {
            let id = gateway.request("session.create", json!({})).await;
            gateway.answer(id, json!({"session_id":"tui:new1"}));
            let id = gateway
                .request(
                    "config.set",
                    json!({"key":"permissions.mode","value":"full","scope":"session","session_id":"tui:new1"}),
                )
                .await;
            if rejected {
                gateway
                    .replies
                    .send(json!({
                        "jsonrpc":"2.0","id":id,
                        "error":{"code":-32602,"data":{"detail":"bad mode"}}
                    }))
                    .unwrap();
            } else {
                gateway.answer(id, json!({"applied":false}));
            }
        })
        .await;
        assert!(matches!(
            updates.as_slice(),
            [Update::Failed(message)]
                if message == "Could not save the permission mode; the message was not sent."
        ));
        assert!(current.is_none());
        assert!(subscription.is_none());
    }
}

#[tokio::test]
async fn clarify_sends_one_aligned_response_and_scopes_the_ack_to_the_request() {
    let updates = run_action(
        Action::AnswerClarify {
            request_id: "ask-2".into(),
            answer: "Mac".into(),
            answers: Some(vec!["".into(), "Mac".into(), "Ship".into()]),
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "clarify.respond",
                    json!({
                        "request_id": "ask-2", "answer": "Mac", "answers": ["", "Mac", "Ship"]
                    }),
                )
                .await;
            gateway.answer(id, json!({"ok": true}));
        },
    )
    .await;
    assert!(matches!(updates.as_slice(), [Update::ClarifyClosed(id)] if id == "ask-2"));
}

#[tokio::test]
async fn clarify_legacy_payload_omits_answers_and_an_expired_id_is_closed() {
    let updates = run_action(
        Action::AnswerClarify {
            request_id: "old".into(),
            answer: "yes".into(),
            answers: None,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "clarify.respond",
                    json!({"request_id": "old", "answer": "yes"}),
                )
                .await;
            gateway.answer(id, json!({"ok": false}));
        },
    )
    .await;
    assert!(matches!(updates.as_slice(), [Update::ClarifyClosed(id)] if id == "old"));
}

#[tokio::test]
async fn clarify_rejection_names_only_the_failed_request() {
    let updates = run_action(
        Action::AnswerClarify {
            request_id: "failed".into(),
            answer: "yes".into(),
            answers: None,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "clarify.respond",
                    json!({"request_id": "failed", "answer": "yes"}),
                )
                .await;
            gateway
                .replies
                .send(json!({"id": id, "error": {"code": -32602, "message": "refused"}}))
                .unwrap();
        },
    )
    .await;
    assert!(
        matches!(updates.as_slice(), [Update::ClarifyError { request_id, .. }] if request_id == "failed")
    );
}

#[test]
fn clarify_pushes_reach_background_sessions_between_foreground_subscriptions() {
    let push = |method: &str, params: Value| {
        let push = serde_json::from_value(json!({"method":method,"params":params})).unwrap();
        route_push(push, None, None, &VecDeque::new())
    };
    let request = push(
        "clarify.request",
        json!({"request_id":"one","conversation_id":"a","question":"Build?","choices":[]}),
    );
    assert!(matches!(request, Some(Update::Clarify(req)) if req.conversation_id == "a"));
    let close = push("clarify.closed", json!({"request_id":"one"}));
    assert!(matches!(close, Some(Update::ClarifyClosed(id)) if id == "one"));
}

#[tokio::test]
async fn knowledge_add_files_the_document_before_indexing_and_refreshes_counts() {
    let updates = run_action(
        Action::AddKnowledgeNote {
            base_id: "b".into(),
            folder_id: "f".into(),
            title: "Notes".into(),
            text: "Body".into(),
        },
        async |mut gateway| {
            let request = gateway
                .request(
                    "knowledge.documents.add_note",
                    json!({"base_id":"b","title":"Notes","text":"Body"}),
                )
                .await;
            gateway.answer(request, json!({"document":{"id":"d","status":"pending"}}));
            let request = gateway
                .request(
                    "knowledge.documents.move",
                    json!({"document_id":"d","folder_id":"f"}),
                )
                .await;
            gateway.answer(
                request,
                json!({"document":{"id":"d","folder_id":"f","status":"pending"}}),
            );
            let request = gateway
                .request("knowledge.folders.list", json!({"base_id":"b"}))
                .await;
            gateway.answer(request, json!({"folders":[]}));
            let request = gateway
                .request("knowledge.documents.index", json!({"document_id":"d"}))
                .await;
            gateway.answer(request, json!({"document":{"id":"d","status":"ready"}}));
            for method in [
                "knowledge.documents.list",
                "knowledge.bases.list",
                "knowledge.folders.list",
            ] {
                let params = if method == "knowledge.bases.list" {
                    json!({})
                } else {
                    json!({"base_id":"b"})
                };
                let request = gateway.request(method, params).await;
                gateway.answer(request, json!({}));
            }
        },
    )
    .await;
    assert!(
        matches!(updates.first(),Some(Update::KnowledgeIndexing(id,doc)) if id=="b"&&doc.id=="d"&&doc.folder_id=="f")
    );
    assert!(matches!(updates.last(),Some(Update::KnowledgeRebuilt(id)) if id=="d"));
}

#[tokio::test]
async fn hub_search_returns_the_page_or_the_gateway_detail() {
    let updates = run_action(
        Action::HubSearch {
            query: "review".into(),
            category: "DEV".into(),
            page: 1,
            limit: 8,
            epoch: 7,
            more: false,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "skillhub.search",
                    json!({"query":"review","category":"DEV","page":1,"limit":8}),
                )
                .await;
            gateway.answer(
                id,
                json!({
                    "items": [{
                        "id": "sh-a",
                        "skill_id": "sh-a",
                        "name": "code-review",
                        "installed": false,
                        "tags": ["review"]
                    }],
                    "total": 1,
                    "page": 1,
                    "limit": 8,
                    "base_url": "https://skillhub.evermind.ai"
                }),
            );
        },
    )
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [Update::HubSearch { epoch: 7, page: 1, more: false, answer: Some(answer), error: None }]
                if answer.items.len() == 1 && answer.items[0].name == "code-review" && answer.total == 1
        ),
        "unexpected updates"
    );
    let failed = run_action(
        Action::HubSearch {
            query: "".into(),
            category: "".into(),
            page: 1,
            limit: 8,
            epoch: 2,
            more: false,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "skillhub.search",
                    json!({"query":"","category":"","page":1,"limit":8}),
                )
                .await;
            gateway
                .replies
                .send(json!({
                    "id": id,
                    "error": {"code": -32000, "data": {"detail": "hub down"}}
                }))
                .unwrap();
        },
    )
    .await;
    assert!(
        matches!(
            failed.as_slice(),
            [Update::HubSearch { epoch: 2, answer: None, error: Some(error), .. }] if error == "hub down"
        ),
        "unexpected updates"
    );
}

#[tokio::test]
async fn hub_install_blocks_by_frontmatter_name_and_reloads() {
    let updates = run_action(
        Action::HubInstall {
            id: "sh-a".into(),
            skill_id: "sh-a".into(),
            name: "My Skill!".into(),
            scope: "global".into(),
            project_dir: None,
            overwrite: false,
            enable: false,
        },
        async |mut gateway| {
            let id = gateway
                .request("skillhub.install", json!({"id":"sh-a","scope":"global"}))
                .await;
            gateway.answer(
                id,
                json!({
                    "name": "MySkill",
                    "path": "~/.raven/workspace/skills/MySkill",
                    "files": ["SKILL.md"],
                    "skipped": [],
                    "replaced": false,
                    "size_bytes": 2048,
                    "install_count": 0,
                    "scope": "global",
                    "skill_name": "my-skill"
                }),
            );
            let id = gateway
                .request(
                    "skills.manage",
                    json!({"action":"block","query":"my-skill"}),
                )
                .await;
            gateway.answer(id, json!({}));
            let id = gateway.request("ext.list", json!({})).await;
            gateway.answer(id, json!({"skills":[],"tools":[],"mcp":[]}));
            let id = gateway.request("settings.get", json!({})).await;
            gateway.answer(
                id,
                json!({
                    "config_path": "",
                    "settings": {},
                    "skill_hub_on": false,
                    "project_skills_on": true
                }),
            );
        },
    )
    .await;
    assert!(
        matches!(
            updates.first(),
            Some(Update::HubInstalled { item_id, block_name, enable: false, result, .. })
                if item_id == "sh-a" && block_name == "my-skill" && result.name == "MySkill"
        ),
        "unexpected updates"
    );
    assert!(
        updates
            .iter()
            .any(|update| matches!(update, Update::Ext { .. })),
        "unexpected updates"
    );
}

#[tokio::test]
async fn hub_install_resolves_the_block_name_from_refreshed_rows() {
    let updates = run_action(
        Action::HubInstall {
            id: "sh-a".into(),
            skill_id: "sh-a".into(),
            name: "My Skill!".into(),
            scope: "global".into(),
            project_dir: None,
            overwrite: true,
            enable: true,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "skillhub.install",
                    json!({"id":"sh-a","scope":"global","overwrite":true}),
                )
                .await;
            gateway.answer(
                id,
                json!({
                    "name": "MySkill",
                    "path": "~/.raven/workspace/skills/MySkill",
                    "files": ["SKILL.md"],
                    "skipped": [],
                    "replaced": true,
                    "size_bytes": 2048,
                    "install_count": 0,
                    "scope": "global"
                }),
            );
            let id = gateway.request("ext.list", json!({})).await;
            gateway.answer(
                id,
                json!({"skills":[{
                    "name":"my-skill","source":"workspace","hub":true,"hub_id":"sh-a"
                }],"tools":[],"mcp":[]}),
            );
            let id = gateway
                .request(
                    "skills.manage",
                    json!({"action":"unblock","query":"my-skill"}),
                )
                .await;
            gateway.answer(id, json!({}));
            let id = gateway.request("ext.list", json!({})).await;
            gateway.answer(
                id,
                json!({"skills":[{
                    "name":"my-skill","source":"workspace","hub":true,"hub_id":"sh-a"
                }],"tools":[],"mcp":[]}),
            );
            let id = gateway.request("settings.get", json!({})).await;
            gateway.answer(
                id,
                json!({
                    "config_path": "",
                    "settings": {},
                    "skill_hub_on": false,
                    "project_skills_on": true
                }),
            );
        },
    )
    .await;
    assert!(
        matches!(
            updates.first(),
            Some(Update::HubInstalled { block_name, enable: true, .. }) if block_name == "my-skill"
        ),
        "unexpected updates"
    );
}

#[tokio::test]
async fn hub_install_conflict_is_reported_with_its_flag() {
    let updates = run_action(
        Action::HubInstall {
            id: "sh-a".into(),
            skill_id: "sh-a".into(),
            name: "My Skill!".into(),
            scope: "global".into(),
            project_dir: None,
            overwrite: false,
            enable: true,
        },
        async |mut gateway| {
            let id = gateway
                .request("skillhub.install", json!({"id":"sh-a","scope":"global"}))
                .await;
            gateway
                .replies
                .send(json!({
                    "id": id,
                    "error": {
                        "code": -32000,
                        "data": {
                            "detail": "a local skill named MySkill already exists",
                            "conflict": true
                        }
                    }
                }))
                .unwrap();
        },
    )
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [Update::HubInstallFailed { item_id, message, conflict: true }]
                if item_id == "sh-a" && message == "a local skill named MySkill already exists"
        ),
        "unexpected updates"
    );
}

#[tokio::test]
async fn hub_remove_reaches_both_scopes_and_reloads() {
    let updates = run_action(
        Action::HubRemove {
            item_id: "sh-a".into(),
            item_name: "tool".into(),
            global_name: "tool".into(),
            project_name: "MySkill".into(),
            global: true,
            project: true,
            project_dir: Some("/work/raven".into()),
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "skillhub.remove",
                    json!({"name":"tool","scope":"global"}),
                )
                .await;
            gateway.answer(id, json!({"removed":true,"name":"tool","scope":"global"}));
            let id = gateway
                .request(
                    "skillhub.remove",
                    json!({"name":"MySkill","scope":"project","project_dir":"/work/raven"}),
                )
                .await;
            gateway.answer(
                id,
                json!({"removed":true,"name":"MySkill","scope":"project"}),
            );
            let id = gateway.request("ext.list", json!({})).await;
            gateway.answer(id, json!({"skills":[],"tools":[],"mcp":[]}));
            let id = gateway.request("settings.get", json!({})).await;
            gateway.answer(
                id,
                json!({
                    "config_path": "",
                    "settings": {},
                    "skill_hub_on": false,
                    "project_skills_on": true
                }),
            );
            let id = gateway
                .request(
                    "skills.manage",
                    json!({"action":"project_list","project_dir":"/work/raven"}),
                )
                .await;
            gateway.answer(
                id,
                json!({"project_dir":"/work/raven","project_skills_enabled":true,"project_skills":[]}),
            );
        },
    )
    .await;
    assert!(
        matches!(
            updates
                .iter()
                .find(|update| matches!(update, Update::HubRemoved { .. })),
            Some(Update::HubRemoved {
                removed_global: true,
                removed_project: true,
                error: None,
                ..
            })
        ),
        "unexpected updates"
    );
}

#[tokio::test]
async fn pick_project_dir_returns_the_host_choice() {
    let updates = run_action(Action::PickProjectDir, async |mut gateway| {
        let id = gateway.request("fs.pick_dir", json!({})).await;
        gateway.answer(id, json!({"path":"/work/raven","ok":true}));
    })
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [Update::ProjectDirPicked { path, ok: true }] if path == "/work/raven"
        ),
        "unexpected updates"
    );
}

#[tokio::test]
async fn browser_favicons_share_an_origin_and_do_not_block_other_replies() {
    let (sent, requests) = mpsc::unbounded_channel();
    let (replies, incoming) = mpsc::unbounded_channel();
    let mut rpc = Rpc::new(TestWire {
        sent,
        replies: incoming,
    });
    let mut gateway = Gateway { requests, replies };
    let tabs = serde_json::from_value::<Vec<crate::protocol::BrowserTab>>(json!([
        {"index":0,"url":"about:blank"},
        {"index":1,"url":"https://a.test/one"},
        {"index":2,"url":"https://a.test/two"},
        {"index":3,"url":"https://b.test/"}
    ]))
    .unwrap();
    rpc.request_favicons(&tabs).await.unwrap();
    rpc.request_favicons(&tabs).await.unwrap();
    let a = gateway
        .request("browser.favicon", json!({"url":"https://a.test"}))
        .await;
    let b = gateway
        .request("browser.favicon", json!({"url":"https://b.test"}))
        .await;
    assert!(gateway.requests.try_recv().is_err());
    let id = rpc.send_request("browser.state", json!({})).await.unwrap();
    gateway.answer(b, json!({"found":false}));
    gateway.answer(a, json!({"found":true,"origin":"https://a.test","png":"iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFElEQVR4nGMQEBD4/+HDh/8MMAYATHQJ/VjECjQAAAAASUVORK5CYII="}));
    gateway.answer(json!(id), json!({"ok":true}));
    let reply: BrowserState = rpc.wait_for("browser.state", id).await.unwrap();
    assert!(reply.ok);
    assert_eq!(rpc.buffered.len(), 1);
    assert!(
        matches!(route_push(rpc.buffered.pop().unwrap(),None,None,&rpc.background),Some(Update::BrowserFavicon{origin,..}) if origin == "https://a.test")
    );
}

fn connect_action(cancel: oneshot::Receiver<()>, ceiling_ms: u64, grace_ms: u64) -> Action {
    Action::ConnectPresetOnMachine {
        machine: "box".into(),
        preset: "codex".into(),
        remote_cwd: String::new(),
        generation: 7,
        cancel,
        ceiling_ms,
        grace_ms,
    }
}

#[tokio::test]
async fn a_machine_connect_lands_and_reloads_the_roster_and_presets() {
    let (_stop, cancel) = oneshot::channel();
    let updates = run_action(connect_action(cancel, 1_000, 50), async |mut gateway| {
        let id = gateway
            .request("subagents.add", json!({"preset":"codex","machine":"box"}))
            .await;
        gateway.answer(id, json!({"added":true,"name":"codex@box"}));
        let id = gateway
            .request("subagents.list", json!({"probe":false}))
            .await;
        gateway.answer(id, json!({"rows":[]}));
        let id = gateway.request("subagents.presets", json!({})).await;
        gateway.answer(id, json!({"presets":[]}));
    })
    .await;
    assert!(
        matches!(
            &updates[0],
            Update::PresetConnected {
                generation: 7,
                kind: MachineConnectKind::Connect,
                name,
                ok: true,
                cancelled: false,
                late: false,
                ..
            } if name == "codex@box"
        ),
        "expected the connect to land"
    );
    assert!(matches!(updates[1], Update::ExtAgents { .. }));
    assert!(matches!(updates[2], Update::SubagentPresets(_)));
}

#[tokio::test]
async fn cancelling_a_machine_connect_stops_it_through_test_cancel() {
    let (stop, cancel) = oneshot::channel();
    let updates = run_action(
        connect_action(cancel, 1_000, 40),
        async move |mut gateway| {
            let _add = gateway
                .request("subagents.add", json!({"preset":"codex","machine":"box"}))
                .await;
            stop.send(()).unwrap();
            let stop_id = gateway
                .request("subagents.test_cancel", json!({"name":"codex@box"}))
                .await;
            gateway.answer(stop_id, json!({"cancelled":true}));
            tokio::time::sleep(std::time::Duration::from_millis(150)).await;
        },
    )
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [Update::MachineConnectStopped {
                generation: 7,
                stopped: MachineConnectStopped::Cancelled
            }]
        ),
        "expected cancelled"
    );
}

#[tokio::test]
async fn a_cancel_that_finds_nothing_running_turns_into_a_missed_outcome() {
    let (stop, cancel) = oneshot::channel();
    let updates = run_action(connect_action(cancel, 100, 30), async move |mut gateway| {
        let _add = gateway
            .request("subagents.add", json!({"preset":"codex","machine":"box"}))
            .await;
        stop.send(()).unwrap();
        let stop_id = gateway
            .request("subagents.test_cancel", json!({"name":"codex@box"}))
            .await;
        gateway.answer(stop_id, json!({"cancelled":false}));
        tokio::time::sleep(std::time::Duration::from_millis(250)).await;
    })
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [
                Update::MachineConnectLate { generation: 7 },
                Update::MachineConnectStopped {
                    generation: 7,
                    stopped: MachineConnectStopped::Missed
                }
            ]
        ),
        "expected late then missed"
    );
}

#[tokio::test]
async fn a_cancel_without_a_stop_answer_is_unconfirmed() {
    let (stop, cancel) = oneshot::channel();
    let updates = run_action(
        connect_action(cancel, 1_000, 30),
        async move |mut gateway| {
            let _add = gateway
                .request("subagents.add", json!({"preset":"codex","machine":"box"}))
                .await;
            stop.send(()).unwrap();
            let _stop = gateway
                .request("subagents.test_cancel", json!({"name":"codex@box"}))
                .await;
            tokio::time::sleep(std::time::Duration::from_millis(150)).await;
        },
    )
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [Update::MachineConnectStopped {
                generation: 7,
                stopped: MachineConnectStopped::Unconfirmed
            }]
        ),
        "expected unconfirmed"
    );
}

#[tokio::test]
async fn a_cancelled_connect_refusal_reports_cancelled() {
    let (stop, cancel) = oneshot::channel();
    let updates = run_action(
        connect_action(cancel, 1_000, 50),
        async move |mut gateway| {
            let add = gateway
                .request("subagents.add", json!({"preset":"codex","machine":"box"}))
                .await;
            stop.send(()).unwrap();
            let stop_id = gateway
                .request("subagents.test_cancel", json!({"name":"codex@box"}))
                .await;
            gateway.answer(stop_id, json!({"cancelled":true}));
            gateway
                .replies
                .send(json!({
                    "jsonrpc":"2.0",
                    "id": add,
                    "error": {
                        "code": -32603,
                        "message": "cancelled",
                        "data": {"detail": "cancelled by the reader", "cancelled": true}
                    }
                }))
                .unwrap();
        },
    )
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [Update::PresetConnected {
                generation: 7,
                kind: MachineConnectKind::Connect,
                name,
                ok: false,
                cancelled: true,
                late: false,
                ..
            }] if name == "codex@box"
        ),
        "expected a cancelled refusal"
    );
}

#[tokio::test]
async fn a_machine_connect_that_times_out_stops_its_run() {
    let (_stop, cancel) = oneshot::channel();
    let updates = run_action(connect_action(cancel, 30, 30), async |mut gateway| {
        let _add = gateway
            .request("subagents.add", json!({"preset":"codex","machine":"box"}))
            .await;
        let _stop = gateway
            .request("subagents.test_cancel", json!({"name":"codex@box"}))
            .await;
        tokio::time::sleep(std::time::Duration::from_millis(200)).await;
    })
    .await;
    assert!(
        matches!(
            updates.as_slice(),
            [Update::MachineConnectStopped {
                generation: 7,
                stopped: MachineConnectStopped::Timeout
            }]
        ),
        "expected timeout"
    );
}

#[tokio::test]
async fn task_records_use_the_selected_session_and_the_right_address() {
    for kind in ["dag", "spawn"] {
        let req = crate::app::NodeRead {
            session: "s1".into(),
            pane: 3,
            kind: kind.into(),
            task: "job".into(),
            node: "step".into(),
            version: 2,
            file: None,
        };
        let updates = run_action(Action::ReadTaskNode(req), async |mut gateway| {
            if kind == "dag" {
                let id = gateway
                    .request(
                        "dag.node",
                        json!({"session_key":"s1","run_id":"job","node":"step"}),
                    )
                    .await;
                gateway.answer(
                    id,
                    json!({"node":{"run_id":"job","node":"step","prompt":"go","messages":[]}}),
                );
            } else {
                let id = gateway
                    .request("subagent.context", json!({"session_id":"s1","id":"step"}))
                    .await;
                gateway.answer(
                    id,
                    json!({"id":"step","messages":[{"role":"user","text":"go"}]}),
                );
            }
        })
        .await;
        assert!(
            matches!(updates.as_slice(),[Update::TaskRecord(req,Some(rec))] if req.pane==3 && rec.dispatch()==Some("go"))
        );
    }
}

#[tokio::test]
async fn a_transcript_lookup_requests_just_one_task() {
    let req = crate::app::TaskLookup {
        session: "s1".into(),
        kind: "dag".into(),
        id: "run".into(),
        open: true,
        attempt: 0,
        epoch: 1,
    };
    let updates = run_action(Action::LookupTask(req), async |mut gateway| {
        let id = gateway
            .request(
                "tasks.list",
                json!({"session_key":"s1","kind":"dag","id":"run"}),
            )
            .await;
        gateway.answer(id, json!({"tasks":[{"kind":"dag","id":"run"}]}));
    })
    .await;
    assert!(matches!(updates.as_slice(),[Update::TaskResult(_,Some(row),false)] if row.id=="run"));
}

#[tokio::test]
async fn delegated_calls_are_read_by_session_id_not_the_instance_key() {
    let updates = run_action(Action::LoadDelegations("s1".into()), async |mut gateway| {
        let id = gateway
            .request("subagent.list", json!({"session_id":"s1"}))
            .await;
        gateway.answer(
            id,
            json!({"items":[{"id":"a","agent":null,"label":"Plan","status":"ok"}]}),
        );
    })
    .await;
    assert!(
        matches!(updates.as_slice(),[Update::Delegations{session,items:Some(rows),absent:false}] if session=="s1" && rows[0].id=="a")
    );
    let stale = run_action(Action::LoadDelegations("s2".into()), async |_| {}).await;
    assert!(stale.is_empty());
}

#[tokio::test]
async fn stopping_a_spawn_reloads_the_conversation_and_releases_its_button() {
    let updates = run_action(
        Action::CancelTask {
            session_key: "s1".into(),
            task_id: "node".into(),
            agent: "worker".into(),
            handle: "review".into(),
            epoch: 18,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "subagent.cancel_instance",
                    json!({"session_key":"s1","agent":"worker","handle":"review"}),
                )
                .await;
            gateway.answer(id, json!({"found":true}));
            let read = gateway
                .request("tasks.list", json!({"session_key":"s1"}))
                .await;
            gateway.answer(read, json!({"tasks":[]}));
        },
    )
    .await;
    assert!(
        matches!(updates.as_slice(),[Update::TaskStopped{key,found:true,..},Update::Tasks{epoch:18,..}] if key=="spawn:node")
    );
}

#[tokio::test]
async fn a_foreign_group_reads_the_tasks_of_its_own_session() {
    let updates = run_action(
        Action::LoadTaskBoard {
            session_key: "other".into(),
        },
        async |mut gateway| {
            let id = gateway
                .request("tasks.board", json!({"session_key":"other"}))
                .await;
            gateway.answer(id, json!({"board":{"groups":[]}}));
            let read = gateway
                .request("tasks.list", json!({"session_key":"other"}))
                .await;
            gateway.answer(read, json!({"tasks":[{"kind":"dag","id":"run"}]}));
        },
    )
    .await;
    assert!(
        matches!(updates.as_slice(),[Update::ThreadRows{session,rows},Update::TaskBoard{session_key,..}] if session=="other" && session_key==session && rows[0].id=="run")
    );
}

#[tokio::test]
async fn opening_a_session_after_a_refused_subscribe_still_shows_it_with_a_toast() {
    let updates = run_action(
        Action::Open(Session::new("b".into(), "B")),
        async |mut gateway| {
            let id = gateway
                .request("session.resume", json!({"session_id":"b"}))
                .await;
            gateway.answer(id, json!({"session_id":"b"}));
            let id = gateway
                .request("turn.subscribe", json!({"session_key":"b"}))
                .await;
            gateway
                .replies
                .send(json!({
                    "jsonrpc":"2.0",
                    "id":id,
                    "error":{"code":-32603,"data":{"detail":"stream down"}}
                }))
                .unwrap();
            for method in ["approval.pending", "credential.pending"] {
                let id = gateway.request(method, json!({"session_id":"b"})).await;
                gateway.answer(id, json!({"requests":[]}));
            }
        },
    )
    .await;
    let toast = crate::i18n::shared_fill("gui.op.subscribe_failed", &[("detail", "stream down")]);
    assert!(matches!(
        updates.as_slice(),
        [Update::Toast(message), Update::Opened { session, .. }]
            if message == &toast && session.id == "b"
    ));
}

#[tokio::test]
async fn opening_a_session_that_fails_says_the_open_failed_toast() {
    let updates = run_action(
        Action::Open(Session::new("b".into(), "B")),
        async |mut gateway| {
            let id = gateway
                .request("session.resume", json!({"session_id":"b"}))
                .await;
            gateway
                .replies
                .send(json!({
                    "jsonrpc":"2.0",
                    "id":id,
                    "error":{"code":-32603,"data":{"detail":"gone"}}
                }))
                .unwrap();
        },
    )
    .await;
    assert!(matches!(
        updates.as_slice(),
        [Update::OpenFailed(detail)] if detail == "gone"
    ));
}

#[tokio::test]
async fn a_refused_model_switch_says_the_switch_failed_toast() {
    let updates = run_action(
        Action::ChooseModel {
            model: "m1".into(),
            provider: "p".into(),
            typed: false,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "config.set",
                    json!({"key":"model","value":"m1","provider":"p","session_id":"s1"}),
                )
                .await;
            gateway.answer(id, json!({"applied":false}));
        },
    )
    .await;
    let detail = crate::i18n::shared("gui.model.refused").expect("shared refused copy");
    assert!(matches!(
        updates.as_slice(),
        [Update::ModelSwitchFailed(said)] if said == &detail
    ));
}

#[tokio::test]
async fn a_model_switch_says_which_model_landed() {
    let updates = run_action(
        Action::ChooseModel {
            model: "vendor/m1".into(),
            provider: "p".into(),
            typed: false,
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "config.set",
                    json!({"key":"model","value":"vendor/m1","provider":"p","session_id":"s1"}),
                )
                .await;
            gateway.answer(id, json!({"applied":true}));
        },
    )
    .await;
    let toast = crate::i18n::shared_fill("gui.model.pick_switched", &[("name", "m1")]);
    assert!(matches!(
        updates.as_slice(),
        [Update::ModelChosen { model, .. }, Update::Toast(message)]
            if model == "vendor/m1" && message == &toast
    ));
}

#[tokio::test]
async fn a_tool_toggle_saves_for_the_next_turn_and_reports_a_refusal() {
    let updates = run_action(
        Action::ToggleTool {
            name: "exec".into(),
            enabled: true,
            disabled: vec![],
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "settings.set",
                    json!({"key":"tools.disabledTools","value":[]}),
                )
                .await;
            gateway.answer(id, json!({"applied":true}));
            let id = gateway.request("ext.list", json!({})).await;
            gateway.answer(id, json!({}));
            let id = gateway.request("settings.get", json!({})).await;
            gateway.answer(id, json!({}));
        },
    )
    .await;
    let toast = crate::i18n::shared("gui.op.saved_next_turn").expect("shared saved copy");
    assert!(matches!(
        updates.first(),
        Some(Update::PluginToast(message)) if message == &toast
    ));

    let updates = run_action(
        Action::ToggleTool {
            name: "exec".into(),
            enabled: false,
            disabled: vec!["exec".into()],
        },
        async |mut gateway| {
            let id = gateway
                .request(
                    "settings.set",
                    json!({"key":"tools.disabledTools","value":["exec"]}),
                )
                .await;
            gateway
                .replies
                .send(json!({
                    "jsonrpc":"2.0",
                    "id":id,
                    "error":{"code":-32602,"data":{"detail":"denied"}}
                }))
                .unwrap();
        },
    )
    .await;
    assert!(matches!(
        updates.as_slice(),
        [Update::OperationFailed(detail)] if detail == "denied"
    ));
}
