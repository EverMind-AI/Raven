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
            Update::TaskStopped { found: true },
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
        gateway.answer(id, json!({}));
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
        let id=gateway.request("knowledge.bases.settings",json!({"base_id":"b","embedding_provider":"vendor","embedding_model":"embed","top_k":6,"chunk_size":512,"chunk_overlap":20,"separator":".","table_context_size":0,"image_context_size":0})).await;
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
