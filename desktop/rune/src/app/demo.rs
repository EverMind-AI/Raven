//! Built-in sample state shared by Rune preview scenes and headless tests.

use super::*;

impl State {
    pub(super) fn demo_trajectory_detail(&mut self, id: &str, request: u64, tx: &mut Tx) {
        let Some(entry) = self
            .trajectory_entries
            .iter()
            .flatten()
            .find(|e| e.entry_id == id)
            .cloned()
        else {
            return;
        };
        let mut blocks = vec![
            TrajectoryBlockDescriptor {
                id: "content".into(),
                renderer: "text".into(),
                availability: "available".into(),
                preview: Some(json!(entry.preview.clone().unwrap_or_default())),
                ..Default::default()
            },
            TrajectoryBlockDescriptor {
                id: "raw".into(),
                renderer: "json".into(),
                availability: "available".into(),
                preview: Some(json!({
                    "entry": entry.entry_id,
                    "span": entry.span_name,
                    "kind": entry.kind,
                })),
                ..Default::default()
            },
        ];
        if let Some(model) = entry.meta.get("model").and_then(|value| value.as_str()) {
            blocks.insert(
                1,
                TrajectoryBlockDescriptor {
                    id: "model".into(),
                    renderer: "key_values".into(),
                    availability: "available".into(),
                    preview: Some(json!([{"key": "model", "value": model}])),
                    total_items: Some(1),
                    ..Default::default()
                },
            );
        }
        let detail = TrajectoryDetail {
            entry_id: id.into(),
            entry_revision: entry.revision,
            epoch: "demo-epoch".into(),
            kind: entry.kind.clone(),
            span_name: entry.span_name.clone(),
            slot: entry.slot.clone(),
            operation_status: entry.operation_status.clone(),
            failure_entry: entry.failure_entry,
            blocks,
            ..Default::default()
        };
        self.trajectory_blocks.insert(
            "content".into(),
            json!({"text": entry.preview.clone().unwrap_or_default()}),
        );
        self.trajectory_blocks.insert(
            "raw".into(),
            json!({"value": {"entry": id, "span": entry.span_name, "preview": entry.preview}}),
        );
        if let Some(model) = entry.meta.get("model").and_then(|value| value.as_str()) {
            self.trajectory_blocks.insert(
                "model".into(),
                json!({"items": [{"key": "model", "value": model}]}),
            );
        }
        self.apply(
            Update::TrajectoryDetail {
                request,
                detail: Box::new(detail),
            },
            tx,
        );
    }

    pub fn demo(&mut self) {
        self.connection = Connection::Demo;
        self.tasks_filter = "all".into();
        self.tasks_session_filter = None;
        self.tasks_completed_open = false;
        self.tasks_show_completed = false;
        self.task_board_view = TaskBoardView::default();
        self.tasks_session_menu_open = false;
        self.boards_error = false;
        // The preview host has a folder dialog, so the row that opens it is
        // there for the reader to see.
        self.folder_dialog = true;
        // The preview host is a mac: the file actions name the file manager
        // it has, and the applications a file can be handed to.
        self.host_platform = "mac".into();
        self.host_is_local = true;
        let session = Session::new("demo:checks".into(), "Review the release checks");
        let mut pinned = Session::new("demo:plan".into(), "Plan the next release");
        pinned.pinned = true;
        let mut cron = Session::new("cron:nightly".into(), "Nightly digest");
        cron.source = "cron".into();
        let mut imported = Session::new("imported:notes".into(), "Release notes pack");
        imported.source = "imported".into();
        self.sessions = vec![
            session.clone(),
            Session::new("demo:docs".into(), "Outline the setup guide"),
            Session::new("demo:notes".into(), "Sort the project notes"),
            pinned,
            cron,
            imported,
        ];
        self.selected = Some(session);
        self.add(
            Role::User,
            "Review the release checks and flag anything that could block the build.".into(),
        );
        // The message a search hit names, so the demo can open the
        // conversation at it.
        if let Some(entry) = self.entries.last() {
            self.message_entries.insert(0, entry.id);
        }
        self.add(
            Role::Raven,
            concat!(
                "I found three checks that matter for this release. ",
                "The first two cover the code and the third confirms the bundle can launch.\n\n",
                "1. **Source checks** cover formatting and the RPC contract.\n",
                "2. **Session tests** cover streaming, cancellation and reconnect.\n",
                "3. **Bundle smoke test** opens the signed app and starts a session.\n\n",
                "The [release checklist](https://raven.evermind.ai/docs/checks) lists all of them.\n\n",
                "The notes it reads live in `/work/raven/notes.md`, and the checks run from `raven/main.rs`.\n\n",
                "The [release notes](/work/raven/release.csv) list what the tag carries."
            )
            .into(),
        );
        // The first turn happened days ago, so the transcript shows both forms
        // a moment can take: a date for the older one, a clock for the rest.
        let earlier = crate::clock::now().days_ago(3);
        for entry in self.entries.iter_mut() {
            entry.when = Some(earlier);
        }
        self.add_delivery(Delivery {
            kind: "spawn".into(),
            label: "Check the release notes".into(),
            agent: Some("hermes".into()),
            status: "ok".into(),
            body: "The release notes read well.".into(),
            truncated: false,
            run_id: None,
            node_id: None,
        });
        self.add_artifact(Deliverable {
            path: "/tmp/demo/release-notes.md".into(),
            name: "release-notes.md".into(),
            title: Some("Release notes".into()),
            description: Some("The notes this release carries.".into()),
            size: 1284,
            media_type: "text/markdown".into(),
            download_path: "/files/release-notes.md".into(),
            created_at: "2026-12-17T06:00:00Z".into(),
            missing: false,
        });
        self.add_runtime_turn(
            "cron".into(),
            "Write the release digest.".into(),
            "every 5m".into(),
            Some(earlier),
        );
        self.add_notice(Notice {
            kind: "action_blocked".into(),
            detail: "The write was refused.".into(),
        });
        self.add(
            Role::Thinking,
            "The notes claim version 1.4, so they are one release behind.".into(),
        );
        // A command that ends by saying how it ended: the exit code is
        // the tool's own last line, and the reader reads the rest.
        self.add_tool(ToolCall {
            delegation: None,
            name: "exec".into(),
            label: "cat release-notes.md".into(),
            ok: true,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: "Release notes for 1.4\nExit code: 0".into(),
            media: None,
            path: None,
            url: None,
            question: None,
            ask_user_outcome: None,
            hunk: None,
            via: false,
            citations: Vec::new(),
        });
        self.add(
            Role::Raven,
            concat!(
                "The release notes still name version 1.4, and the build is 1.5.\n\n",
                "The checks run like this:\n\n",
                "```sh\n",
                "cargo test --workspace\n",
                "```"
            )
            .into(),
        );
        self.add(
            Role::User,
            concat!(
                "Review the release checks and flag anything that could block the build.\n\n",
                "Walk through them one by one:\n",
                "1. the source checks, and what they actually cover;\n",
                "2. the session tests, and how long the whole set takes;\n",
                "3. the bundle smoke test, and what it opens when it runs;\n",
                "4. anything that has been failing on main this week;\n",
                "5. whether the release notes still match the code as it stands.\n\n",
                "For each point say what you found, then say what you would do about it.\n",
                "If a check is not worth running, say so and say why.\n",
                "Also tell me which of the three you would run first on a clean machine,\n",
                "and what you would skip if the run has to finish inside ten minutes.\n",
                "Finish with the one thing you would fix before the release goes out.\n",
                "[Attachment: release-notes.md (path: /tmp/demo/release-notes.md)]\n",
                "[Attachment: session-report.md (path: /tmp/demo/session-report.md)]\n",
                "[Attachment: check-list.md (path: /tmp/demo/check-list.md)]"
            )
            .into(),
        );
        self.fold_turns();
        self.composer = TextEdit::new("Show me the session test results.");
        let mut acme_labels = BTreeMap::new();
        acme_labels.insert(
            "acme-chat-1".into(),
            serde_json::from_value::<crate::protocol::ModelLabel>(serde_json::json!({
                "label": "Acme Chat 1",
                "capabilities": ["reasoning", "function-call"],
                "input_modalities": ["text"],
                "output_modalities": ["text"],
                "context_window": 128000
            }))
            .expect("demo model label"),
        );
        self.models = Some(ModelOptions {
            model: String::new(),
            provider: String::new(),
            providers: vec![ProviderModels {
                slug: "acme".into(),
                name: "Acme".into(),
                authenticated: true,
                has_key: true,
                is_current: true,
                api_base: None,
                default_api_base: None,
                models: vec!["acme-chat-1".into()],
                configured_models: Vec::new(),
                accepts_api_key: true,
                needs_api_base: false,
                auth_type: String::new(),
                key_url: Some("https://console.example.test/keys".into()),
                homepage: None,
                gateway: false,
                route_names: Vec::new(),
                extra_headers: BTreeMap::new(),
                protocols: BTreeMap::new(),
                protocol_overrides: BTreeMap::new(),
                model_labels: acme_labels,
                warning: String::new(),
                total_models: 1,
                image_api: false,
                video_api: false,
            }],
            oauth_completed_attempts: BTreeMap::new(),
        });
        self.provider = Some("acme".into());
        self.provider_candidates_for = None;
        self.provider_candidates = vec![
            ModelCandidate {
                id: "acme-chat-1".into(),
                label: "Acme Chat 1".into(),
                kind: "text".into(),
                added: true,
                source: "live".into(),
                description: None,
                ..Default::default()
            },
            ModelCandidate {
                id: "acme-chat-2".into(),
                label: "Acme Chat 2".into(),
                kind: "text".into(),
                added: false,
                source: "live".into(),
                description: None,
                capabilities: vec!["reasoning".into()],
                input_modalities: vec!["text".into()],
                output_modalities: vec!["text".into()],
                context_window: Some(1_000_000),
                ..Default::default()
            },
        ];
        self.subagent_instances = Some(vec![
            InstanceRow {
                agent: "hermes".into(),
                handle: "hermes-1".into(),
                kind: "cli".into(),
                status: "ok".into(),
                title: Some("Check the release notes".into()),
                run_title: None,
                resumable: true,
                updated_at_ms: Some(1_767_000_000_000),
                created_at_ms: Some(1_766_000_000_000),
                run_id: None,
                node_id: None,
                turn_started_at_ms: None,
            },
            InstanceRow {
                agent: "researcher".into(),
                handle: "researcher-1".into(),
                kind: "acp".into(),
                status: "running".into(),
                title: Some("Look up the signing policy".into()),
                run_title: Some("Check the release checks".into()),
                resumable: false,
                updated_at_ms: Some(1_767_000_060_000),
                created_at_ms: Some(1_766_000_000_000),
                run_id: Some("run-7".into()),
                node_id: Some("look-up".into()),
                turn_started_at_ms: Some(crate::clock::now_ms().saturating_sub(65_000)),
            },
        ]);
        self.subagent_instance_selected = Some(("hermes".into(), "hermes-1".into()));
        self.subagent_instance_turns = Some(vec![
            DirectTurn {
                call_id: "log-0".into(),
                role: "user".into(),
                content: "Check the release notes and flag anything stale.".into(),
                at_ms: Some(1_767_000_000_000),
                reasoning_content: None,
                tool_call_id: None,
                tool_calls: Vec::new(),
                live: false,
                steer: false,
                interrupted: false,
            },
            DirectTurn {
                call_id: "log-1".into(),
                role: "assistant".into(),
                content: "The notes name version 1.4 while the build is 1.5.".into(),
                at_ms: Some(1_767_000_030_000),
                reasoning_content: None,
                tool_call_id: None,
                tool_calls: vec![InstanceToolCall {
                    id: "call-1".into(),
                    name: "read_file".into(),
                    arguments: "{}".into(),
                }],
                live: false,
                steer: false,
                interrupted: false,
            },
        ]);
        self.subagent_pending_handoff = 2;
        let hermes_key = ("hermes".to_owned(), "hermes-1".to_owned());
        self.instance_modes.insert(
            hermes_key.clone(),
            SubagentInstanceModeReply {
                mode: Some("careful".into()),
                inherited: Some("balanced".into()),
                available_modes: vec![
                    SubagentModeOption {
                        id: "fast".into(),
                        name: Some("Fast".into()),
                        description: Some("Answers quickly, with less depth.".into()),
                    },
                    SubagentModeOption {
                        id: "careful".into(),
                        name: Some("Careful".into()),
                        description: None,
                    },
                ],
            },
        );
        self.instance_models.insert(
            hermes_key,
            SubagentInstanceModelReply {
                model: Some("anthropic/claude-sonnet".into()),
                available_models: vec![ModelChoice {
                    value: "anthropic/claude-sonnet".into(),
                    name: "Claude Sonnet".into(),
                    group: "anthropic".into(),
                }],
            },
        );
        self.extagents_rows = Some(vec![
            ExtAgentRow {
                probe_missing: None,
                routes: Vec::new(),
                name: "claude_code".into(),
                preset: Some("claude_code".into()),
                kind: "cli".into(),
                description: "Claude Code on the command line.".into(),
                enabled: true,
                configured: true,
                builtin: false,
                vendored: false,
                own: false,
                machine: Some("lab-box".into()),
                probe_status: "ready".into(),
                probe_detail: String::new(),
                group: "installed".into(),
                has_api_key: false,
                stateful: false,
                test_running: false,
                building: false,
                effort_choices: Vec::new(),
                effort: None,
                needs_auth: false,
                last_test_ok: None,
                last_test_detail: None,
                last_test_at_ms: None,
                last_test_remedy: None,
                upgrade_to: None,
                installation: None,
                model: None,
                model_choices: Vec::new(),
                model_source: String::new(),
            },
            ExtAgentRow {
                probe_missing: None,
                routes: Vec::new(),
                name: "codex".into(),
                preset: Some("codex".into()),
                kind: "cli".into(),
                description: "OpenAI Codex, switched off for now.".into(),
                enabled: false,
                configured: true,
                builtin: false,
                vendored: false,
                own: false,
                machine: None,
                probe_status: "ready".into(),
                probe_detail: String::new(),
                group: "installed".into(),
                has_api_key: false,
                stateful: false,
                test_running: false,
                building: false,
                effort_choices: Vec::new(),
                effort: None,
                needs_auth: false,
                last_test_ok: None,
                last_test_detail: None,
                last_test_at_ms: None,
                last_test_remedy: None,
                upgrade_to: None,
                installation: None,
                model: None,
                model_choices: Vec::new(),
                model_source: String::new(),
            },
            ExtAgentRow {
                probe_missing: None,
                routes: Vec::new(),
                name: "gemini_cli".into(),
                preset: Some("gemini_cli".into()),
                kind: "cli".into(),
                description: "Gemini CLI, not on this computer yet.".into(),
                enabled: false,
                configured: false,
                builtin: false,
                vendored: false,
                own: false,
                machine: None,
                probe_status: "missing".into(),
                probe_detail: "the gemini command was not found on this computer".into(),
                group: "uninstalled".into(),
                has_api_key: false,
                stateful: false,
                test_running: false,
                building: false,
                effort_choices: Vec::new(),
                effort: None,
                needs_auth: false,
                last_test_ok: None,
                last_test_detail: None,
                last_test_at_ms: None,
                last_test_remedy: None,
                upgrade_to: None,
                installation: Some(AgentInstallation {
                    availability: "auto".into(),
                    reason: String::new(),
                    method: Some("npx".into()),
                    prepared: None,
                    candidate_version: None,
                    operation: None,
                }),
                model: None,
                model_choices: Vec::new(),
                model_source: String::new(),
            },
            ExtAgentRow {
                probe_missing: None,
                routes: Vec::new(),
                name: "mira_agent".into(),
                preset: Some("mira".into()),
                kind: "acp".into(),
                description: "An agent reached over ACP.".into(),
                enabled: true,
                configured: true,
                builtin: false,
                vendored: false,
                own: false,
                machine: None,
                probe_status: "ready".into(),
                probe_detail: String::new(),
                group: "installed".into(),
                has_api_key: false,
                stateful: true,
                test_running: false,
                building: false,
                effort_choices: Vec::new(),
                effort: None,
                needs_auth: false,
                last_test_ok: None,
                last_test_detail: None,
                last_test_at_ms: None,
                last_test_remedy: None,
                upgrade_to: None,
                installation: None,
                model: Some("gpt-5".into()),
                model_choices: vec![
                    ModelChoice {
                        value: "gpt-5".into(),
                        name: "GPT-5".into(),
                        group: "OpenAI".into(),
                    },
                    ModelChoice {
                        value: "claude-sonnet".into(),
                        name: "Claude Sonnet".into(),
                        group: "Anthropic".into(),
                    },
                ],
                model_source: "agent".into(),
            },
            ExtAgentRow {
                probe_missing: None,
                routes: Vec::new(),
                name: "gpt_agent".into(),
                preset: None,
                kind: "openai".into(),
                description: "An OpenAI agent, keyed by its own API key.".into(),
                enabled: true,
                configured: true,
                builtin: false,
                vendored: false,
                own: false,
                machine: None,
                probe_status: "ready".into(),
                probe_detail: String::new(),
                group: "installed".into(),
                has_api_key: false,
                stateful: false,
                test_running: false,
                building: false,
                effort_choices: Vec::new(),
                effort: None,
                needs_auth: false,
                last_test_ok: None,
                last_test_detail: None,
                last_test_at_ms: None,
                last_test_remedy: None,
                upgrade_to: None,
                installation: None,
                model: None,
                model_choices: Vec::new(),
                model_source: String::new(),
            },
        ]);
        self.agent_failed.insert(
            "claude_code".into(),
            AgentFailure {
                kind: AgentFailureKind::Connect,
                detail: "the key this agent uses was refused.".into(),
                remedy: None,
            },
        );
        self.machines = Some(vec![
            MachineRow {
                id: "lab-box".into(),
                name: "Lab box".into(),
                transport: "ssh".into(),
                state: "idle".into(),
                detail: String::new(),
                agents: 0,
                node_version: Some("1.5.0".into()),
                node_current: true,
                auth: Some("key".into()),
                install: None,
                paths: vec!["/data/alice/projects".into()],
                problems: Vec::new(),
                agents_here: vec!["claude_code@lab-box".into()],
                agents_off_here: Vec::new(),
            },
            MachineRow {
                id: "gpu-box".into(),
                name: "GPU box".into(),
                transport: "ssh".into(),
                state: "off".into(),
                detail: String::new(),
                agents: 0,
                node_version: None,
                node_current: false,
                auth: Some("password".into()),
                install: None,
                paths: Vec::new(),
                problems: vec!["No Raven node on it yet.".into()],
                agents_here: Vec::new(),
                agents_off_here: vec!["codex@gpu-box".into()],
            },
        ]);
        self.subagent_presets = Some(vec![
            PresetChoice {
                preset: "claude_code".into(),
                name: "Claude Code".into(),
                kind: "cli".into(),
                description: "Claude Code on the command line.".into(),
                connected_here: false,
                on_machines: vec!["lab-box".into()],
                off_on_machines: Vec::new(),
            },
            PresetChoice {
                preset: "codex".into(),
                name: "Codex".into(),
                kind: "cli".into(),
                description: "OpenAI Codex on the command line.".into(),
                connected_here: true,
                on_machines: Vec::new(),
                off_on_machines: vec![PresetOffEntry {
                    machine: "gpu-box".into(),
                    name: "codex@gpu-box".into(),
                }],
            },
            PresetChoice {
                preset: "gemini_cli".into(),
                name: "Gemini CLI".into(),
                kind: "cli".into(),
                description: "Gemini CLI on the command line.".into(),
                connected_here: false,
                on_machines: Vec::new(),
                off_on_machines: Vec::new(),
            },
        ]);
        // A turn in the plan is blocked on a tool call: the approval waits
        // in that conversation, and the rail says the conversation is
        // waiting on the reader.
        self.approvals.insert(
            "ap-1".into(),
            Approval {
                approval_id: "ap-1".into(),
                conversation_id: Some("demo:plan".into()),
                command: "git commit -m \"release 1.4\"".into(),
                description: "A commit of the release notes.".into(),
                kind: "shell.exec".into(),
                family: String::new(),
                suggested_pattern: "git commit *".into(),
                origin: None,
                // The engine's own account of the call: the card lays it out
                // by its kind, the way the web client's does.
                evidence: json!({"command": "git commit -m \"release 1.4\""}),
            },
        );
        // The card belongs to the conversation that asked for it: a tool
        // in the plan asked for a key, so the card waits in that
        // conversation and not in the one on screen.
        self.credential_queue.push(CredentialRequest {
            request_id: "cred-1".into(),
            conversation_id: "demo:plan".into(),
            label: "The key the release plan tool read".into(),
            note: "It is written to the settings file on this computer.".into(),
            replaces: false,
        });
        // A question waits in another conversation: the reader finds it
        // there, the way a question raised mid-turn waits for its turn.
        self.receive_clarify(ClarifyRequest {
            conversation_id: "demo:notes".into(),
            request_id: "clarify-1".into(),
            current: crate::protocol::ClarifyQuestion {
                question: "Which of these should be sorted first?".into(),
                choices: Some(vec![
                    "The release notes".into(),
                    "The setup guide".into(),
                    "The session transcripts".into(),
                ]),
                header: "Sort the project notes".into(),
                recommended: "The release notes".into(),
                multi_select: false,
            },
            batch: Vec::new(),
            index: 0,
            total: 1,
        });
        self.dag_runs = Some(vec![DagRunRow {
            id: "run-1".into(),
            kind: "dag".into(),
            task_summary: Some("Check the release checks".into()),
            status: "completed".into(),
        }]);
        self.dag_selected = Some("run-1".into());
        self.dag_snapshot = Some(DagRunSnapshot {
            run_id: "run-1".into(),
            finalized: true,
            task_summary: Some("Check the release checks".into()),
            files: vec![
                DagSnapshotNode {
                    node: "read_notes".into(),
                    subagent: "hermes".into(),
                    depends_on: Vec::new(),
                    status: "completed".into(),
                    node_summary: Some("The notes name version 1.4.".into()),
                    error: None,
                    ..Default::default()
                },
                DagSnapshotNode {
                    node: "compare".into(),
                    subagent: "researcher".into(),
                    depends_on: vec!["read_notes".into()],
                    status: "failed".into(),
                    node_summary: Some("The comparison could not run.".into()),
                    error: Some("the model gave up".into()),
                    ..Default::default()
                },
            ],
            summary: DagSummary {
                total: 2,
                completed: 1,
                failed: 1,
                skipped: 0,
                cancelled: 0,
            },
        });
        self.dag_node = Some(DagNodeDetail {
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
            messages: vec![SubagentMessage {
                role: "user".into(),
                text: "Read the release notes.".into(),
                ..SubagentMessage::default()
            }],
        });
        self.local_keys = vec!["~/.ssh/id_ed25519".into(), "~/.ssh/id_rsa".into()];
        self.skill_hub_on = true;
        self.project_skills_on = true;
        self.ext_skills = vec![
            ExtSkill {
                name: "note-taking".into(),
                description: "Keep structured notes in the workspace.".into(),
                source: "builtin".into(),
                path: String::new(),
                always: true,
                hub: false,
                hub_id: String::new(),
                blocked: false,
            },
            ExtSkill {
                name: "pdf-review".into(),
                description: "Read a PDF and summarise what it says.".into(),
                source: "workspace".into(),
                path: String::new(),
                always: false,
                hub: true,
                hub_id: "pdf-review".into(),
                blocked: false,
            },
        ];
        self.ext_mcp = vec![McpServer {
            name: "docs".into(),
            transport: "sse".into(),
            state: "error".into(),
            connected: false,
            tool_count: 3,
            error: Some("connection refused".into()),
            enabled: true,
            auth_url: None,
            auth: Some("oauth".into()),
            credentialed: Some(true),
        }];
        self.ext_tools = vec![
            ExtTool {
                name: "web_search".into(),
                description: "Search the web.".into(),
                enabled: true,
                mcp_server: None,
                needs: None,
                builtin: Some(false),
            },
            ExtTool {
                name: "image_generate".into(),
                description: "Generate an image from a prompt.".into(),
                enabled: true,
                mcp_server: None,
                needs: None,
                builtin: Some(false),
            },
            ExtTool {
                name: "read_file".into(),
                description: "Read a file from the workspace.".into(),
                enabled: true,
                mcp_server: None,
                needs: None,
                builtin: Some(false),
            },
        ];
        self.ext_packages = vec![AgentPluginRow {
            name: "acme-pack".into(),
            version: "1.2.0".into(),
            description: "Adds a docs server and skills.".into(),
            source: "/tmp/packages/acme-pack".into(),
            notes: vec!["Signed by the publisher.".into()],
            skills: vec!["docs-search".into(), "note-export".into()],
            skills_imported: false,
            problems: Vec::new(),
            mcp: AgentPluginMcp {
                servers: vec![AgentPluginServer {
                    name: "acme-pack__docs".into(),
                    state: "connected".into(),
                    error: None,
                }],
                allowed: false,
                live: false,
                problems: Vec::new(),
            },
        }];
        self.skills_loaded = true;
        self.ext_packages_loaded = true;
        self.skills_view = SkillsView::All;
        self.hub_query = TextEdit::new("");
        self.hub_query_seen.clear();
        self.hub_query_due = None;
        self.hub_cat.clear();
        self.hub_sort = HubSort::Rank;
        self.hub_sort_open = false;
        self.hub_items = Self::demo_hub_items();
        self.hub_total = self.hub_items.len() as u64;
        self.hub_page = 1;
        self.hub_base = "https://skillhub.evermind.ai".into();
        self.hub_loading = false;
        self.hub_more = false;
        self.hub_loaded = true;
        self.hub_err = None;
        self.hub_stats = Some(Self::demo_hub_stats());
        self.hub_detail_id.clear();
        self.hub_detail = None;
        self.hub_detail_busy = false;
        self.hub_install_id.clear();
        self.hub_install_err = None;
        self.hub_install_conflict = false;
        self.hub_scope = HubScope::Global;
        self.hub_overwrite = false;
        self.hub_enable = true;
        self.hub_install_busy = false;
        self.hub_remove_busy = false;
        self.hub_remove_ask = None;
        self.pending_hub_removal = None;
        self.project_unsupported = false;
        self.picker_owner = None;
        self.project_picking = false;
        self.project_show_drives = false;
        self.project_use_after_browse = None;
        self.web_vendor_menu_open = false;
        let now_ms = epoch_ms();
        self.cron = Some(vec![
            CronJob {
                id: "digest".into(),
                name: "Nightly digest".into(),
                enabled: true,
                kind: "cron".into(),
                expr: "30 9 * * *".into(),
                every_ms: None,
                at_ms: None,
                tz: String::new(),
                message: "Write the release digest.".into(),
                next_run_at_ms: Some(now_ms + 3_600_000),
                last_run_at_ms: Some(now_ms - 1_800_000),
                last_status: Some("ok".into()),
                last_error: None,
            },
            CronJob {
                id: "standup".into(),
                name: "Standup notes".into(),
                enabled: false,
                kind: "every".into(),
                expr: String::new(),
                every_ms: Some(7_200_000),
                at_ms: None,
                tz: String::new(),
                message: "Collect the standup notes.".into(),
                next_run_at_ms: None,
                last_run_at_ms: Some(now_ms - 1_800_000),
                last_status: Some("error".into()),
                last_error: Some("The gateway refused the job.".into()),
            },
        ]);
        self.cron_runs = vec![
            CronRunEntry {
                at_ms: Some(now_ms - 1_800_000),
                ok: true,
                preview: "The digest is ready.".into(),
            },
            CronRunEntry {
                at_ms: Some(now_ms - 86_400_000),
                ok: false,
                preview: "The gateway refused the job.".into(),
            },
        ];
        self.cron_runs_id = Some("digest".into());
        self.version = Some(("1.5.0".into(), "1.5.0".into(), "1.0".into()));
        self.about_config_path = Some("~/.raven/config.json".into());
        self.about_workspace = Some("~/.raven/workspace".into());
        self.settings_raw = serde_json::from_value(serde_json::json!({
            "sessionTitle": {"model": "acme-chat-1", "provider": "acme"}
        }))
        .expect("demo settings");
        self.usage = Some(crate::protocol::SettingsUsage {
            days: 30,
            from: "2026-12-02".into(),
            to: "2026-12-31".into(),
            daily: vec![
                crate::protocol::DailyUsage {
                    date: "2026-12-30".into(),
                    calls: 12,
                    cost_usd: Some(0.42),
                },
                crate::protocol::DailyUsage {
                    date: "2026-12-31".into(),
                    calls: 5,
                    cost_usd: Some(0.18),
                },
            ],
            llm: crate::protocol::LlmUsage {
                total: crate::protocol::UsageTotals {
                    calls: 17,
                    input_tokens: Some(120_000),
                    output_tokens: Some(34_000),
                    cache_read_tokens: Some(30_000),
                    cost_usd: Some(0.60),
                    cost_missing_calls: 0,
                },
                models: vec![
                    crate::protocol::UsageModel {
                        model: "acme-chat-1".into(),
                        calls: 15,
                        input_tokens: Some(100_000),
                        output_tokens: Some(30_000),
                        cache_read_tokens: Some(25_000),
                        cache_write_tokens: Some(4_000),
                        cost_usd: Some(0.60),
                    },
                    crate::protocol::UsageModel {
                        model: "acme-chat-2".into(),
                        calls: 2,
                        input_tokens: Some(20_000),
                        output_tokens: Some(4_000),
                        cache_read_tokens: Some(5_000),
                        cache_write_tokens: None,
                        cost_usd: None,
                    },
                ],
            },
            tools: crate::protocol::ToolUsage {
                total: 3,
                counts: vec![
                    crate::protocol::ToolCount {
                        name: "web_search".into(),
                        count: 2,
                    },
                    crate::protocol::ToolCount {
                        name: "read_file".into(),
                        count: 1,
                    },
                ],
            },
        });
        self.memory_stats = Some(MemoryStats {
            ok: true,
            backend: Some("everos".into()),
            episodes: 18,
            profiles: 2,
            agent_cases: 4,
            agent_skills: 1,
            note: None,
            available_backends: vec!["everos".into(), "everos-cloud".into()],
            local_running: false,
            local_startable: true,
            cloud_key_set: false,
            everme_status: None,
        });
        self.knowledge_status = Some(KnowledgeStatus {
            extensions: vec![".md".into()],
            configured: true,
            model: "bge-m3".into(),
            provider: "local".into(),
        });
        self.knowledge_bases = Some(vec![KnowledgeBase {
            smart_chunking: true,
            pinned: false,
            starred: false,
            created_at: String::new(),
            id: "demo".into(),
            name: "Release notes".into(),
            description: "Notes and specs for the release checklist.".into(),
            documents: 1,
            chunks: 2,
            embedding_provider: String::new(),
            embedding_model: "bge-m3".into(),
            top_k: 6,
            separator: "\n\n".into(),
            chunk_size: 2048,
            chunk_overlap: 215,
            table_context_size: 64,
            image_context_size: 64,
        }]);
        self.knowledge_base = None;
        self.knowledge_folders = Some(vec![KnowledgeFolder {
            id: "f1".into(),
            name: "Specs".into(),
            documents: 0,
        }]);
        self.knowledge_docs = Some(vec![KnowledgeDocument {
            updated_at: "2026-12-17T10:30:00Z".into(),
            id: "doc-1".into(),
            source: "release-notes.md".into(),
            media_type: "text/markdown".into(),
            size: 2048,
            status: "ready".into(),
            chunk_count: 2,
            error: String::new(),
            warning: String::new(),
            folder_id: String::new(),
        }]);
        self.knowledge_chunks = Some(vec![
            KnowledgeChunk {
                chunk_index: 0,
                total_chunks: 2,
                text: "The release captain reads the checklist from the top: the build, the migration, and the note to the on-call.".into(),
                layout_type: "text".into(),
                page_number: Some(1),
                page_end: None,
                heading_path: vec!["Release checks".into()],
                chunk_id: "chunk-1".into(),
                enabled: true,
                manual: false,
                has_crop: true,
                regions: vec![crate::protocol::KnowledgeRegion {
                    page_number: 1, x0: 110., top: 110., x1: 590., bottom: 210.,
                }],
            },
            KnowledgeChunk {
                chunk_index: 1,
                total_chunks: 2,
                text: "A build that is green on the branch is not green on the release, and the second run is the one that counts.".into(),
                layout_type: "text".into(),
                page_number: Some(2),
                page_end: None,
                heading_path: vec!["Release checks".into(), "The build".into()],
                chunk_id: "chunk-2".into(),
                enabled: true,
                manual: false,
                has_crop: false,
                regions: vec![crate::protocol::KnowledgeRegion {
                    page_number: 2, x0: 110., top: 230., x1: 590., bottom: 330.,
                }],
            },
        ]);
        self.knowledge_pages = vec![
            KnowledgePageRow {
                number: 1,
                width: 600.0,
                height: 800.0,
            },
            KnowledgePageRow {
                number: 2,
                width: 600.0,
                height: 800.0,
            },
        ];
        self.knowledge_page_image = Some(demo_page_picture());
        self.kb
            .preview
            .crops
            .insert("chunk-1".into(), Some(demo_page_region(22, 22, 96, 20)));
        self.knowledge_chunk_total = 2;
        // A recorded turn, so the trajectory page has an entry and its
        // blocks to show.
        self.trajectory_session = Some("demo:checks".into());
        self.trajectory_epoch = "demo-epoch".into();
        self.trajectory_state = Some(TrajectoryState {
            enabled: true,
            recording_enabled: true,
        });
        self.trajectory_phase = "ready".into();
        self.trajectory_index_state = Some(TrajectoryIndexState {
            phase: "ready".into(),
            ..Default::default()
        });
        self.trajectory_complete = true;
        let stamp = |second| format!("2026-12-17T06:00:{second:02}Z");
        let span = |n, kind: &str, name: &str, turn: &str, start, end, preview: &str| {
            let worker = turn != "T1";
            TrajectoryEntry {
                entry_id: format!("entry-{n}"),
                revision: if n == 1 { 3 } else { 1 },
                sort_key: vec![json!(stamp(start)), json!(n)],
                kind: kind.into(),
                span_name: name.into(),
                slot: kind.into(),
                trace_id: format!("demo-{turn}"),
                span_id: format!("span-{n}"),
                turn_span_id: Some(turn.into()),
                turn_number: Some(if worker { 2 } else { 1 }),
                origin: if worker { "subagent" } else { "main" }.into(),
                event_time: stamp(start),
                operation_status: "ok".into(),
                operation_start: Some(stamp(start)),
                operation_end: Some(stamp(end)),
                preview: Some(preview.into()),
                ..Default::default()
            }
        };
        let mut main_call = span(
            1,
            "llm.output",
            "llm.call",
            "T1",
            0,
            12,
            "Review the release notes",
        );
        main_call.turn_start = true;
        main_call.meta.insert("model".into(), json!("raven-chat"));
        main_call.meta.insert("delta".into(), json!("first"));
        let mut coder = span(
            2,
            "tool.output",
            "subagent.run",
            "T1",
            2,
            4,
            "Fix the flaky retry",
        );
        coder.opens_subagent_scope = Some("runA".into());
        coder.meta.insert("agent".into(), json!("coder"));
        coder.meta.insert("instance".into(), json!("coder-1"));
        coder.meta.insert("tool".into(), json!("spawn"));
        let mut writer = span(
            3,
            "tool.output",
            "subagent.run",
            "T1",
            3,
            5,
            "Update the retry docs",
        );
        writer.opens_subagent_scope = Some("runB".into());
        writer.meta.insert("agent".into(), json!("writer"));
        writer.meta.insert("tool".into(), json!("spawn"));
        let mut worker_a = span(
            4,
            "llm.output",
            "llm.call",
            "A1",
            4,
            10,
            "Add jitter to the retry delay",
        );
        worker_a.meta.insert("model".into(), json!("raven-chat"));
        let mut worker_b = span(
            6,
            "llm.output",
            "llm.call",
            "B1",
            5,
            11,
            "Draft the docs change",
        );
        worker_b.meta.insert("model".into(), json!("raven-chat"));
        let mut edit = span(
            5,
            "tool.output",
            "tool.call",
            "A1",
            6,
            9,
            "Edit raven/sync.py",
        );
        edit.meta.insert("tool".into(), json!("edit"));
        let mut failed = span(
            7,
            "tool.output",
            "tool.call",
            "T1",
            7,
            8,
            "List issues timed out",
        );
        failed.operation_status = "error".into();
        failed.failure_entry = true;
        failed.meta.insert("tool".into(), json!("bash"));
        self.trajectory_entries = Some(vec![
            main_call,
            coder,
            writer,
            TrajectoryEntry {
                subagent_scope: Some("runA".into()),
                ..worker_a
            },
            TrajectoryEntry {
                subagent_scope: Some("runB".into()),
                ..worker_b
            },
            TrajectoryEntry {
                subagent_scope: Some("runA".into()),
                ..edit
            },
            failed,
        ]);
        self.trajectory_entries_version = 1;
        self.refresh_trajectory_waterfall_from_entries();
        self.trajectory_selected = Some("entry-1".into());
        self.trajectory_details_open = true;
        self.trajectory_detail = Some(TrajectoryDetail {
            entry_id: "entry-1".into(),
            entry_revision: 3,
            epoch: "demo-epoch".into(),
            kind: "llm.output".into(),
            span_name: "llm.call".into(),
            slot: "llm.output".into(),
            operation_status: "ok".into(),
            status_evidence: vec!["outer_only".into()],
            failure_entry: false,
            integrity: Vec::new(),
            notes: vec!["in_progress_snapshot".into()],
            blocks: vec![
                TrajectoryBlockDescriptor {
                    id: "content".into(),
                    renderer: "text".into(),
                    availability: "available".into(),
                    preview: Some(json!(
                        "The release notes read well, and the checklist is clear\u{2026}"
                    )),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "model".into(),
                    renderer: "key_values".into(),
                    availability: "available".into(),
                    preview: Some(json!([
                        {"key": "model", "value": "raven-chat"},
                        {"key": "tools", "value": 3}
                    ])),
                    total_items: Some(3),
                    related_operation: Some("llm.call".into()),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "usage".into(),
                    renderer: "key_values".into(),
                    availability: "available".into(),
                    preview: Some(json!([
                        {"key": "total_tokens", "value": 1650},
                        {"key": "input_tokens", "value": 1200},
                        {"key": "output_tokens", "value": 450}
                    ])),
                    total_items: Some(7),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "timing".into(),
                    renderer: "key_values".into(),
                    availability: "available".into(),
                    preview: Some(json!([
                        {"key": "event_time", "value": "2026-12-17T06:00:00Z"},
                        {"key": "duration_ms", "value": 12000},
                        {"key": "timing_basis", "value": "span_full"}
                    ])),
                    total_items: Some(6),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "relations".into(),
                    renderer: "key_values".into(),
                    availability: "available".into(),
                    preview: None,
                    total_items: Some(4),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "raw".into(),
                    renderer: "json".into(),
                    availability: "available".into(),
                    preview: Some(json!({"entry": "entry-1", "span": "llm.call"})),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "messages".into(),
                    renderer: "messages".into(),
                    availability: "available".into(),
                    preview: Some(json!([
                        {"role": "user", "content": "Read the release notes."}
                    ])),
                    total_items: Some(4),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "outline".into(),
                    renderer: "items".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "files".into(),
                    renderer: "items".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "response".into(),
                    renderer: "key_values".into(),
                    availability: "unavailable".into(),
                    reason: Some("not_recorded".into()),
                    ..Default::default()
                },
            ],
            truncated: false,
            ..Default::default()
        });
        self.trajectory_detail_version = 1;
        self.trajectory_pane_version = 1;
        self.trajectory_blocks.insert(
            "content".into(),
            json!({"text": "The release notes read well, and the checklist is clear."}),
        );
        self.trajectory_blocks.insert(
            "model".into(),
            json!({"items": [
                {"key": "model", "value": "raven-chat", "source": "derived"},
                {"key": "tools", "value": 3},
                {"key": "notes", "value": {"kind": "release", "count": 2}}
            ]}),
        );
        self.trajectory_blocks.insert(
            "usage".into(),
            json!({"items": [
                {"key": "total_tokens", "value": 1650},
                {"key": "input_tokens", "value": 1200},
                {"key": "cache_read_tokens", "value": 200},
                {"key": "cache_write_tokens", "value": 0},
                {"key": "output_tokens", "value": 450},
                {"key": "reasoning_tokens", "value": 50},
                {"key": "cost_total", "value": 0.0021}
            ]}),
        );
        self.trajectory_blocks.insert(
            "timing".into(),
            json!({"items": [
                {"key": "event_time", "value": "2026-12-17T06:00:00Z"},
                {"key": "operation_start", "value": "2026-12-17T06:00:00Z"},
                {"key": "operation_end", "value": "2026-12-17T06:00:12Z"},
                {"key": "duration_ms", "value": 12000},
                {"key": "charged_ms", "value": 12000},
                {"key": "timing_basis", "value": "span_full"}
            ]}),
        );
        self.trajectory_blocks.insert(
            "relations".into(),
            json!({"items": [
                {"key": "trace_id", "value": "demo-T1"},
                {"key": "sibling_entries", "value": ["entry-2", "missing-entry"]},
                {"key": "turn_span_id", "value": "span-2"},
                {"key": "parent_span_id", "value": "span-404"}
            ]}),
        );
        self.trajectory_blocks.insert(
            "raw".into(),
            json!({"value": {"entry": "entry-1", "span": "llm.call", "kind": "llm.output"}}),
        );
        self.trajectory_outline = Some(crate::app::trajectory::OutlineRecord {
            entry_id: "entry-1".into(),
            revision: 3,
            epoch: "demo-epoch".into(),
            items: ["user", "assistant", "tool", "assistant"]
                .iter()
                .enumerate()
                .map(|(index, role)| crate::app::trajectory::OutlineItem {
                    index,
                    role: (*role).into(),
                    bytes: Some(120 + index as u64 * 16),
                    chars: None,
                    preview: match index {
                        0 => "Read the release notes.".into(),
                        1 => "The notes name version 1.4; the checklist is clear.".into(),
                        2 => "release_notes.md".into(),
                        _ => "Everything checks out.".into(),
                    },
                    partial: false,
                    missing: false,
                    cursor: format!("demo-msg-{index}"),
                })
                .collect(),
            total: Some(4),
            next_cursor: None,
            loading: false,
            done: true,
            fault: None,
        });
        self.trajectory_messages = Some(crate::app::trajectory::MessagesRecord {
            entry_id: "entry-1".into(),
            revision: 3,
            epoch: "demo-epoch".into(),
            pages: vec![crate::app::trajectory::MessagePage {
                offset: 0,
                items: vec![
                    json!({"role": "user", "content": "Read the release notes."}),
                    json!({
                        "role": "assistant",
                        "name": "raven",
                        "content": "The notes name version 1.4; the checklist is clear."
                    }),
                    json!({
                        "role": "tool",
                        "name": "read_file",
                        "content": "release_notes.md"
                    }),
                    json!({
                        "role": "assistant",
                        "content": "Everything checks out."
                    }),
                ],
                at: 1,
            }],
            evicted: Vec::new(),
            next_at: 1,
        });
        self.trajectory_files = Some(crate::app::trajectory::FilesRecord {
            entry_id: "entry-1".into(),
            revision: 3,
            epoch: "demo-epoch".into(),
            items: vec![
                crate::app::trajectory::FileEntry {
                    index: 0,
                    key: "release_notes.artifact_path".into(),
                    path: "/work/raven/notes.md".into(),
                    size: Some(820),
                    cursor: "demo-file-0".into(),
                },
                crate::app::trajectory::FileEntry {
                    index: 1,
                    key: "patch.artifact_path".into(),
                    path: "/work/raven/retry.patch".into(),
                    size: Some(14_540),
                    cursor: "demo-file-1".into(),
                },
            ],
            total: Some(2),
            next_cursor: None,
            loading: false,
            done: true,
            capped: false,
            fault: None,
            closed: BTreeSet::new(),
        });
        self.trajectory_file_bodies.insert(
            0,
            json!({"kind": "text", "text": "Release 1.4\n- retry delay is jittered\n- docs updated\n"}),
        );
        self.trajectory_file_bodies.insert(
            1,
            json!({"kind": "json", "value": {"file": "raven/sync.py", "added": 12, "removed": 4}}),
        );
        self.trajectory_block_meta.insert(
            "usage".into(),
            TrajectoryBlockMeta {
                renderer: "key_values".into(),
                availability: "available".into(),
                integrity: Vec::new(),
                truncated: false,
                total_items: Some(7),
                reason: None,
            },
        );
        // A task group waiting on the reader, so the board has a card with a
        // question of its own.
        // The work the conversation delegated, so the tasks page has
        // something of its own to show.
        let now = crate::clock::now_ms() as i64;
        self.task_rows = vec![
            TaskRow {
                id: "call-1".into(),
                kind: "spawn".into(),
                agent: Some("Raven-Code".into()),
                handle: Some("handle-1".into()),
                task_summary: Some("Read the release notes".into()),
                status: "running".into(),
                started_at: Some(now - 45_000),
                ended_at: None,
                nodes: vec![TaskNode {
                    node_id: "call-1".into(),
                    agent: "Raven-Code".into(),
                    status: "running".into(),
                    ..Default::default()
                }],
                ..TaskRow::default()
            },
            TaskRow {
                id: "call-2".into(),
                kind: "spawn".into(),
                agent: Some("claude_code".into()),
                handle: Some("handle-2".into()),
                task_summary: Some("Check the build output".into()),
                status: "completed".into(),
                started_at: Some(now - 120_000),
                ended_at: Some(now - 60_000),
                nodes: Vec::new(),
                ..TaskRow::default()
            },
            // A run that delegated steps of its own, so the board of a task's
            // steps has something to draw.
            TaskRow {
                id: "run-1".into(),
                kind: "dag".into(),
                agent: None,
                handle: None,
                task_summary: Some("Run the release playbook".into()),
                status: "running".into(),
                started_at: Some(now - 90_000),
                ended_at: None,
                nodes: vec![
                    TaskNode {
                        node_id: "read-notes".into(),
                        agent: "planner".into(),
                        status: "completed".into(),
                        started_at: Some(now - 90_000),
                        ended_at: Some(now - 62_000),
                        node_summary: Some("Read the release notes".into()),
                        instance: Some("worker-1".into()),
                        depends_on: Vec::new(),
                        tool_call_count: Some(3),
                        files: vec![crate::protocol::TaskFile {
                            op: "edit".into(),
                            path: "notes.md".into(),
                            add: 1,
                            del: 1,
                            ..Default::default()
                        }],
                        attempt_agents: Some(vec!["planner".into(), "planner".into()]),
                        when: Some("ready".into()),
                        ..TaskNode::default()
                    },
                    TaskNode {
                        node_id: "plan".into(),
                        agent: "planner".into(),
                        status: "completed".into(),
                        started_at: Some(now - 60_000),
                        ended_at: Some(now - 40_000),
                        node_summary: Some("Write the release plan".into()),
                        instance: Some("worker-1".into()),
                        depends_on: vec!["read-notes".into()],
                        tool_call_count: Some(2),
                        ..TaskNode::default()
                    },
                    TaskNode {
                        node_id: "build".into(),
                        agent: "builder".into(),
                        status: "running".into(),
                        started_at: Some(now - 38_000),
                        ended_at: None,
                        node_summary: Some("Build the package".into()),
                        instance: Some("worker-2".into()),
                        depends_on: vec!["plan".into()],
                        tool_call_count: Some(5),
                        ..TaskNode::default()
                    },
                    TaskNode {
                        node_id: "check".into(),
                        agent: "checker".into(),
                        status: "pending".into(),
                        started_at: None,
                        ended_at: None,
                        node_summary: Some("Check the artifacts".into()),
                        instance: Some("worker-3".into()),
                        depends_on: vec!["build".into()],
                        tool_call_count: None,
                        ..TaskNode::default()
                    },
                ],
                ..TaskRow::default()
            },
        ];
        // A picture waiting to go with the next message, so the composer
        // shows what it carries.
        if let Some(picture) = demo_poster() {
            self.pictures
                .insert("/work/raven/release-shot.png".into(), picture);
            self.pictures_asked
                .insert("/work/raven/release-shot.png".into());
            self.attachments.push(ComposerAttachment {
                name: "release-shot.png".into(),
                path: "/work/raven/release-shot.png".into(),
                uploading: false,
                size: Some(18_400),
            });
        }
        let cards_now = crate::clock::now_ms() as i64;
        self.boards = Some(TaskBoards {
            cards: vec![
                TaskBoardCard {
                    session_key: "demo:checks".into(),
                    session_title: "Review the release checks".into(),
                    group_id: "g1".into(),
                    title: "Cut the release".into(),
                    summary: "The bundle needs a version bump before it ships.".into(),
                    status: "needs_you".into(),
                    category: "needs_you".into(),
                    created_at: cards_now - 600_000,
                    updated_at: cards_now - 120_000,
                    running_since_ms: None,
                    events: 2,
                    sub_agents: 1,
                },
                TaskBoardCard {
                    session_key: "demo:checks".into(),
                    session_title: "Review the release checks".into(),
                    group_id: "g2".into(),
                    title: "Run the release checks".into(),
                    summary: "The source, session and bundle checks.".into(),
                    status: "running".into(),
                    category: "running".into(),
                    created_at: cards_now - 600_000,
                    updated_at: cards_now - 65_000,
                    running_since_ms: Some(cards_now - 65_000),
                    events: 3,
                    sub_agents: 1,
                },
                TaskBoardCard {
                    session_key: "demo:checks".into(),
                    session_title: "Review the release checks".into(),
                    group_id: "g3".into(),
                    title: "Ship the bundle".into(),
                    summary: "The bundle shipped with the tag.".into(),
                    status: "completed".into(),
                    category: "completed".into(),
                    created_at: cards_now - 300_000,
                    updated_at: cards_now - 60_000,
                    running_since_ms: None,
                    events: 2,
                    sub_agents: 0,
                },
            ],
            completed_count: 1,
            needs_you_count: 1,
        });
        // The step happened when the first conversation began, so a press on
        // it has a turn in this scene to land on.
        let turn_at = self
            .entries
            .first()
            .and_then(|entry| entry.when)
            .map(|when| {
                format!(
                    "{:04}-{:02}-{:02}T{:02}:{:02}:00Z",
                    when.year, when.month, when.day, when.hour, when.minute
                )
            })
            .unwrap_or_else(|| "2026-12-17T06:00:00Z".into());
        self.task_boards.insert(
            "demo:checks".into(),
            TaskBoardReply {
                board: TaskBoardData {
                    version: 1,
                    groups: vec![TaskGroupRow {
                        id: "g1".into(),
                        title: "Cut the release".into(),
                        summary: "The bundle needs a version bump before it ships.".into(),
                        status: "needs_you".into(),
                        created_at: 0,
                        updated_at: 0,
                        steps: vec![TaskStepRow {
                            id: "s1".into(),
                            turn_at,
                            turn_id: None,
                            title: "Checked the release notes".into(),
                            tasks: vec![crate::protocol::TaskLinkRef {
                                kind: "dag".into(),
                                id: "run-1".into(),
                                summary: "Run the release playbook".into(),
                            }],
                            summary: "Which fix should I apply?".into(),
                            questions: vec![
                                "Which fix should I apply?".into(),
                                "Which day should it go out?".into(),
                            ],
                            ..TaskStepRow::default()
                        }],
                    }],
                    ..TaskBoardData::default()
                },
                updating: false,
                ..Default::default()
            },
        );
        self.channels_gateway = true;
        self.channel_qr = Some(ChannelQr {
            name: "weixin".into(),
            phase: ChannelQrPhase::Scan,
            image: Some(demo_qr_code()),
            text: None,
        });
        self.channels = Some(vec![
            ChannelRow {
                name: "slack".into(),
                enabled: true,
                configured: true,
                missing: Vec::new(),
                fields: vec![ChannelField {
                    key: "bot_token".into(),
                    label: "Bot token".into(),
                    required: true,
                    secret: true,
                    set: true,
                }],
                running: Some(true),
                connected: Some(true),
                qr_login: Some(false),
                error: None,
                cannot_start: false,
                cannot_start_reason: None,
            },
            ChannelRow {
                name: "weixin".into(),
                enabled: true,
                configured: true,
                missing: Vec::new(),
                fields: Vec::new(),
                running: Some(true),
                connected: Some(false),
                qr_login: Some(true),
                error: None,
                cannot_start: false,
                cannot_start_reason: None,
            },
            ChannelRow {
                name: "feishu".into(),
                enabled: true,
                configured: true,
                missing: Vec::new(),
                fields: vec![
                    ChannelField {
                        key: "app_id".into(),
                        label: "App ID".into(),
                        required: true,
                        secret: false,
                        set: true,
                    },
                    ChannelField {
                        key: "app_secret".into(),
                        label: "App secret".into(),
                        required: true,
                        secret: true,
                        set: true,
                    },
                ],
                running: Some(false),
                connected: Some(false),
                qr_login: Some(false),
                error: None,
                cannot_start: false,
                cannot_start_reason: None,
            },
            ChannelRow {
                name: "qq".into(),
                enabled: true,
                configured: true,
                missing: Vec::new(),
                fields: vec![ChannelField {
                    key: "app_id".into(),
                    label: "App ID".into(),
                    required: true,
                    secret: false,
                    set: true,
                }],
                running: None,
                connected: None,
                qr_login: None,
                error: None,
                cannot_start: true,
                cannot_start_reason: Some("qq-bot is not installed".into()),
            },
            ChannelRow {
                name: "telegram".into(),
                enabled: false,
                configured: false,
                missing: vec!["bot_token".into()],
                fields: vec![ChannelField {
                    key: "bot_token".into(),
                    label: "Bot token".into(),
                    required: true,
                    secret: true,
                    set: false,
                }],
                running: None,
                connected: None,
                qr_login: None,
                error: None,
                cannot_start: false,
                cannot_start_reason: None,
            },
            ChannelRow {
                name: "email".into(),
                enabled: false,
                configured: false,
                missing: vec!["imap_host".into(), "imap_password".into()],
                fields: vec![
                    ChannelField {
                        key: "imap_host".into(),
                        label: "IMAP host".into(),
                        required: true,
                        secret: false,
                        set: false,
                    },
                    ChannelField {
                        key: "imap_password".into(),
                        label: "IMAP password".into(),
                        required: true,
                        secret: true,
                        set: false,
                    },
                    ChannelField {
                        key: "smtp_host".into(),
                        label: "SMTP host".into(),
                        required: false,
                        secret: false,
                        set: false,
                    },
                    ChannelField {
                        key: "smtp_password".into(),
                        label: "SMTP password".into(),
                        required: false,
                        secret: true,
                        set: false,
                    },
                ],
                running: None,
                connected: None,
                qr_login: None,
                error: None,
                cannot_start: false,
                cannot_start_reason: None,
            },
        ]);
        // The pages the session looked at, the way the web client records
        // them: a url it fetched and the words it searched for.
        let mut fetched = Map::new();
        fetched.insert(
            "url".into(),
            Value::String("https://raven.evermind.ai/docs".into()),
        );
        self.record_page("web_fetch", &fetched);
        let mut searched = Map::new();
        searched.insert(
            "query".into(),
            Value::String("release notes template".into()),
        );
        self.record_page("web_search", &searched);
        // The workspace the preview shows: a folder with a file in it, so
        // the file actions have something to act on.
        self.workspace_path = "/work/raven".into();
        self.workspace_root = Some("/work".into());
        // The files the preview reads for itself: a few of the kinds the
        // workspace reads in their own ways.
        self.demo_files.insert(
            "/work/raven/notes.md".into(),
            concat!(
                "# Release notes\n\n",
                "The checks pass, the notes read well, and the bundle reads its key from the host.\n\n",
                "The notes below are the ones that ship with the tag.\n\n",
                "The [install steps](#install) are the next section.\n\n",
                "## Install\n\n",
                "- The checks run on every push.\n",
                "- The notes ship with the tag.\n",
                "- The key is read from the host, not from the bundle.\n\n",
                "The install reads the key first, and the checks read it after.\n\n",
                "## Verify\n\n",
                "The bundle reads its key from the host, and the tag says which one.[^key]\n\n",
                "A push that fails the checks does not ship the tag.\n\n",
                "The key is named in the host config, and the bundle says which one it wants.\n\n",
                "The checks run on every push, and the tag is written when they pass.\n\n",
                "A note that is wrong is a note that is read again before the tag is written.\n\n",
                "The notes ship with the tag, so the reader sees the same words the build saw.\n\n",
                "[^key]: The key is named in the host config, and the bundle says which one it wants.\n",
            )
            .into(),
        );
        self.demo_files.insert(
            "/work/raven/main.rs".into(),
            "fn main() {\n    let checks = run_checks();\n    if checks.failed() {\n        eprintln!(\"the checks did not pass\");\n    }\n}\n".into(),
        );
        self.demo_files.insert(
            "/work/raven/release.csv".into(),
            "name,kind,size\nnotes.md,document,1284\nrelease.md,document,2048\nchecks.sh,script,312\n".into(),
        );
        self.demo_files.insert(
            "/work/raven/release.json".into(),
            "{\n  \"name\": \"Release 1.4\",\n  \"checks\": [\"unit\", \"smoke\"],\n  \"ready\": true\n}".into(),
        );
        self.demo_files
            .insert("/work/raven/diagram.png".into(), String::new());
        // A file the client cannot draw, so the preview shows what it says
        // about a file of that kind.
        self.demo_files.insert(
            "/work/raven/bundle.bin".into(),
            "\u{0}bundle binary payload\n".into(),
        );
        self.demo_files.insert(
            "/work/raven/guide.pdf".into(),
            "\u{0}PDF-1.7\n%the bytes of a document\n".into(),
        );
        self.demo_files.insert(
            "/work/raven/report.html".into(),
            "<h1>Release report</h1>\n<p>The checks pass.</p>\n".into(),
        );
        self.demo_files.insert(
            "/work/raven/config.json".into(),
            "{\n  \"server\": {\"port\": 8080},\n  \"tags\": [\"release\", \"checks\"]\n}".into(),
        );
        let long_code: String = (1..=2005)
            .map(|index| format!("let line_{index} = {index};\n"))
            .collect();
        self.demo_files
            .insert("/work/raven/long.rs".into(), long_code);
        self.workspace_entries = Some(vec![
            FsEntry {
                name: "notes.md".into(),
                dir: false,
                size: 1284,
            },
            FsEntry {
                name: "diagram.png".into(),
                dir: false,
                size: 110,
            },
            FsEntry {
                name: "main.rs".into(),
                dir: false,
                size: 512,
            },
            FsEntry {
                name: "release.csv".into(),
                dir: false,
                size: 96,
            },
            FsEntry {
                name: "release.json".into(),
                dir: false,
                size: 128,
            },
            FsEntry {
                name: "guide.pdf".into(),
                dir: false,
                size: 4096,
            },
            FsEntry {
                name: "report.html".into(),
                dir: false,
                size: 64,
            },
            FsEntry {
                name: "bundle.bin".into(),
                dir: false,
                size: 512,
            },
            FsEntry {
                name: "docs".into(),
                dir: true,
                size: 0,
            },
            FsEntry {
                name: "config.json".into(),
                dir: false,
                size: 72,
            },
            FsEntry {
                name: "long.rs".into(),
                dir: false,
                size: 24_000,
            },
        ]);
        let notes = self
            .demo_files
            .get("/work/raven/notes.md")
            .cloned()
            .unwrap_or_default();
        self.workspace_preview = Some(("/work/raven/notes.md".into(), notes));
        // A file open in the desk, so the pane shows a file the way the
        // workspace shows one.
        let pane_id = self.desk_next_id;
        self.desk_next_id += 1;
        self.desk_push(DeskPane {
            id: pane_id,
            kind: DeskPaneKind::File,
            title: "release.csv".into(),
            path: "/work/raven/release.csv".into(),
            body: "name,kind,size\nnotes.md,document,1284\nrelease.md,document,2048\nchecks.sh,script,312\n".into(),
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
        // A JSON file beside it, so the pane shows a tree the way the web
        // client shows one.
        let pane_id = self.desk_next_id;
        self.desk_next_id += 1;
        self.desk_push(DeskPane {
            id: pane_id,
            kind: DeskPaneKind::File,
            title: "release.json".into(),
            path: "/work/raven/release.json".into(),
            body: "{\n  \"name\": \"Release 1.4\",\n  \"checks\": [\"unit\", \"smoke\"],\n  \"ready\": true\n}".into(),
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
        // A change the session made, so the desk shows a diff the way the
        // web client shows one.
        self.record_change(
            "/work/raven/main.rs",
            "write",
            2,
            1,
            Some(
                r#"--- main.rs
+++ main.rs
@@ -1,5 +1,6 @@
 fn main() {
-    let checks = run_checks();
+    let checks = run_checks();
+    let report = write_report(&checks);
     if checks.failed() {
         eprintln!("the checks did not pass");
     }
"#,
            ),
        );
        // The preview keeps a second conversation, so a reader can walk
        // between them and meet the card a tool asked for.
        let checks = std::mem::take(&mut self.entries);
        // A picture the reader sent, so a reader meets it where the web
        // client shows it: above the question it belongs to.
        self.add(
            Role::User,
            concat!(
                "Plan the next release.\n\n",
                "[Image: build-failure.png (path: /work/raven/build-failure.png)]"
            )
            .into(),
        );
        if let Some(picture) = demo_poster() {
            self.pictures
                .insert("/work/raven/build-failure.png".into(), picture);
            self.pictures_asked
                .insert("/work/raven/build-failure.png".into());
        }
        // A command that failed, so a reader sees what a failure says about
        // itself without opening its detail.
        self.add_tool(ToolCall {
            delegation: None,
            name: "exec".into(),
            label: "cargo test --workspace".into(),
            ok: false,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: concat!(
                "error: the bundle key is not set\n",
                "error[E0433]: failed to resolve: `crate::config`\n",
                "Exit code: 1\n",
            )
            .into(),
            media: None,
            path: None,
            url: None,
            question: None,
            ask_user_outcome: None,
            hunk: None,
            via: false,
            citations: Vec::new(),
        });
        self.add(
            Role::Raven,
            "Three things stand between us and the release: the checks, the notes and the key the bundle reads.".into(),
        );
        let plan = std::mem::replace(&mut self.entries, checks);
        self.demo_transcripts.insert("demo:plan".into(), plan);
        // A call that came through a server, so a reader meets the name the
        // wire carries and the name the reader wants.
        self.add_tool(ToolCall {
            delegation: None,
            name: "mcp_docs_search_changelog".into(),
            label: "release 1.4".into(),
            ok: true,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: "1.4 ships the bundle key on Friday.".into(),
            media: None,
            path: None,
            url: None,
            question: None,
            ask_user_outcome: None,
            hunk: None,
            via: false,
            citations: Vec::new(),
        });
        // A call that was about a file, so a reader can press the name of
        // the file and have it open.
        self.add_tool(ToolCall {
            delegation: None,
            name: "read_file".into(),
            label: "raven/main.rs".into(),
            ok: true,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: concat!(
                "fn main() {\n",
                "    let checks = run_checks();\n",
                "    if checks.failed() {\n",
                "        eprintln!(\"the checks did not pass\");\n",
                "    }\n",
                "}\n",
                "// The checks are listed in /work/raven/notes.md.\n",
            )
            .into(),
            media: None,
            path: Some("/work/raven/main.rs".into()),
            url: None,
            question: None,
            ask_user_outcome: None,
            hunk: None,
            via: false,
            citations: Vec::new(),
        });
        // A call that made a picture, so a reader meets the picture the
        // card names.
        let poster = "{\"success\": true, \"paths\": [\"/work/raven/shot.png\"]}";
        self.add_tool(ToolCall {
            delegation: None,
            name: "image_generate".into(),
            label: "a poster for release 1.5".into(),
            ok: true,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: poster.into(),
            media: tool_media(poster),
            path: None,
            url: None,
            question: None,
            ask_user_outcome: None,
            hunk: None,
            via: false,
            citations: Vec::new(),
        });
        // The picture the call made, drawn, so a reader can open it on its
        // own.
        if let Some(picture) = demo_poster() {
            self.pictures.insert("/work/raven/shot.png".into(), picture);
            self.pictures_asked.insert("/work/raven/shot.png".into());
        }
        // A call that read a page, so a reader meets the address the card
        // names and can follow it.
        self.add_tool(ToolCall {
            delegation:None,
            name: "web_fetch".into(),
            label: "raven.evermind.ai/docs/checks".into(),
            ok: true,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: concat!(
                "The checklist names the source checks, the session tests and the bundle smoke test.\n",
                "The signing guide lives at https://raven.evermind.ai/docs/signing."
            )
            .into(),
            media: None,
            path: None,
            url: Some("https://raven.evermind.ai/docs/checks".into()),
            question: None,
            ask_user_outcome: None,
            hunk: None,
            via: false,
            citations: Vec::new(),
        });
        // A call that read from a knowledge base, so a reader meets the
        // passages it read and can open where they sit.
        self.add_tool(ToolCall {
            delegation: None,
            name: "knowledge_search".into(),
            label: "the release checklist".into(),
            ok: true,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: concat!(
                "[1] release-notes.md, page 1\n",
                "The release captain reads the checklist from the top: the build, the migration, ",
                "and the note to the on-call."
            )
            .into(),
            media: None,
            path: None,
            url: None,
            question: None,
            ask_user_outcome: None,
            hunk: None,
            via: false,
            citations: vec![Citation {
                base_id: "demo".into(),
                document_id: "doc-1".into(),
                source: "release-notes.md".into(),
                page: Some(1),
                chunk_index: 0,
            }],
        });
        // A question that was only partly answered, so a reader meets the
        // word that says how the question ended.
        self.add_tool(ToolCall {
            delegation: None,
            name: "ask_user".into(),
            label: "Which order should the checks run in?".into(),
            ok: true,
            truncated: false,
            changes: Vec::new(),
            diff: String::new(),
            preview: "Answered: the source checks first.".into(),
            media: None,
            path: None,
            url: None,
            question: Some("Which order should the checks run in?".into()),
            ask_user_outcome: Some("partial"),
            hunk: None,
            via: false,
            citations: Vec::new(),
        });
        // A graph that came back with two of its nodes failed, so a reader
        // meets the word that says how it went.
        self.add_delivery(Delivery {
            kind: "dag".into(),
            label: "Check the release checks".into(),
            agent: None,
            status: "ok".into(),
            run_id: Some("run-1".into()),
            node_id: None,
            body: concat!(
                "1 completed, 2 failed, 0 cancelled, 0 skipped (of 3)\n",
                "\n",
                "Run dir: /work/raven/runs/release-checks\n",
                "\n",
                "Node output files:\n",
                "- source-checks [completed]: /work/raven/runs/release-checks/source-checks.md\n",
                "- session-tests [failed]: (no output file)\n",
                "  error: the session tests timed out\n",
                "- bundle-smoke [failed]: (no output file)\n",
                "  error: the bundle smoke test could not start\n",
            )
            .into(),
            truncated: false,
        });
    }

    /// Replaces the preview transcript with a long conversation for the
    /// benchmarks: each turn is one question and one answer, and the answers
    /// cycle through prose, lists, code and longer notes so row heights vary.
    pub fn bench_transcript(&mut self, turns: usize) {
        self.demo();
        self.entries.clear();
        self.tools.clear();
        self.tool_open.clear();
        self.delivery_open.clear();
        self.ask_clip_open.clear();
        self.ask_files_open.clear();
        self.message_entries.clear();
        self.revision = 0;
        self.live = None;
        self.copied = None;
        self.copied_at = None;
        self.entry_window = 0..0;
        self.away_from_tail = false;
        self.turn_nav_hover = None;
        self.jump = None;
        self.turn_reveal = None;
        let moment = crate::clock::now();
        for turn in 1..=turns {
            let question = format!(
                "Turn {turn}: review step {turn} of the release checklist and say what needs attention."
            );
            self.add_at(Role::User, question, Some(moment));
            let answer = match turn % 4 {
                0 => format!(
                    "Turn {turn} checks the source tree.\n\n\
                     - Formatting drifts in `src/view.rs` around the {turn}th row.\n\
                     - The RPC contract test still passes.\n\
                     - [The checklist](https://raven.evermind.ai/docs/checks) names the rest.\n\n\
                     No blocking issue was found for turn {turn}."
                ),
                1 => format!(
                    "Turn {turn} ran the session tests.\n\n\
                     ```sh\n\
                     cargo test --workspace -- turn_{turn}\n\
                     ```\n\n\
                     The streaming test finished cleanly and the reconnect case passed.\n\
                     The bundle smoke test starts the signed app and opens a session."
                ),
                2 => format!(
                    "Turn {turn} reviewed the release notes.\n\n\
                     1. The version line matches the build.\n\
                     2. The migration notes point at `/work/raven/notes.md`.\n\
                     3. The download list names the right archives.\n\n\
                     The notes are ready for turn {turn}."
                ),
                _ => format!(
                    "Turn {turn} compared the notes with the build output.\n\n\
                     The release carries three checks that matter. The first covers the code \
                     and the contract, the second covers streaming, cancellation and reconnect, \
                     and the third confirms the signed bundle can launch on a clean machine.\n\n\
                     For turn {turn} the only follow-up is to rerun the failing archive check \
                     after the next tag. The run log stays under `/work/raven/runs`.\n\n\
                     Raise the next question when this turn is done."
                ),
            };
            self.add_at(Role::Raven, answer, Some(moment));
        }
        self.entry_window = 0..0;
    }
}

impl State {
    pub(super) fn demo_hub_items() -> Vec<HubItem> {
        vec![
            HubItem {
                id: "sh-code-review".into(),
                skill_id: "sh-code-review".into(),
                name: "code-review".into(),
                description:
                    "Review a change against your own rules and leave a focused checklist.".into(),
                source: "skillhub".into(),
                source_url: "https://skillhub.evermind.ai/skills/code-review".into(),
                category: "DEV".into(),
                quality_score: 0.9,
                install_count: 1200,
                github_star: 300,
                license: "MIT".into(),
                tags: vec!["review".into(), "git".into()],
                installed: false,
                installed_name: String::new(),
            },
            HubItem {
                id: "sh-sql-style".into(),
                skill_id: "sh-sql-style".into(),
                name: "sql-style".into(),
                description: "Keep query formatting, indexes and migrations consistent.".into(),
                source: "skillhub".into(),
                source_url: "https://skillhub.evermind.ai/skills/sql-style".into(),
                category: "DATA".into(),
                quality_score: 0.8,
                install_count: 860,
                github_star: 210,
                license: "MIT".into(),
                tags: vec!["sql".into(), "data".into()],
                installed: true,
                installed_name: "sql-style".into(),
            },
            HubItem {
                id: "sh-pdf-review".into(),
                skill_id: "sh-pdf-review".into(),
                name: "pdf-review".into(),
                description:
                    "Read a PDF, pull out the decisions and flag what needs a second look.".into(),
                source: "skillhub".into(),
                source_url: String::new(),
                category: "DOC-PROC".into(),
                quality_score: 0.75,
                install_count: 640,
                github_star: 120,
                license: "MIT".into(),
                tags: vec!["pdf".into(), "review".into()],
                installed: false,
                installed_name: String::new(),
            },
            HubItem {
                id: "sh-doc-writer".into(),
                skill_id: "sh-doc-writer".into(),
                name: "doc-writer".into(),
                description: "Turn rough notes into a clear README or release note.".into(),
                source: "caller".into(),
                source_url: "javascript:alert(1)".into(),
                category: "WRITING".into(),
                quality_score: 0.7,
                install_count: 420,
                github_star: 88,
                license: "Apache-2.0".into(),
                tags: vec!["docs".into()],
                installed: false,
                installed_name: String::new(),
            },
        ]
    }

    pub(super) fn demo_hub_search(
        query: &str,
        category: &str,
        page: u64,
        limit: u64,
    ) -> HubSearchResult {
        let query = query.trim().to_lowercase();
        let filtered: Vec<HubItem> = Self::demo_hub_items()
            .into_iter()
            .filter(|item| {
                (category.is_empty() || item.category == category)
                    && (query.is_empty()
                        || item.name.to_lowercase().contains(&query)
                        || item.description.to_lowercase().contains(&query))
            })
            .collect();
        let total = filtered.len() as u64;
        let page = page.max(1);
        let limit = limit.max(1);
        let start = ((page - 1) * limit) as usize;
        let items = filtered
            .into_iter()
            .skip(start)
            .take(limit as usize)
            .collect();
        HubSearchResult {
            items,
            total,
            page,
            limit,
            base_url: "https://skillhub.evermind.ai".into(),
        }
    }

    pub(super) fn demo_hub_stats() -> HubStats {
        HubStats {
            searched: 12,
            used: 3,
        }
    }

    pub(super) fn demo_hub_detail(item: &HubItem) -> HubDetail {
        HubDetail {
            item: item.clone(),
            files: vec!["SKILL.md".into(), "notes.md".into()],
            skill_md: format!("# {}\n\n{}\n", item.name, item.description),
            body_tokens: 900,
            subscores: HubSubscores {
                utility: 8,
                robustness: 7,
                safety: 9,
                flags: Vec::new(),
            },
        }
    }

    pub(super) fn demo_dirs(path: Option<&str>) -> FsDirsReply {
        let base = path
            .map(str::trim)
            .filter(|path| !path.is_empty())
            .unwrap_or("/home/me")
            .to_owned();
        let parent = if base == "/" {
            None
        } else {
            let trimmed = base.trim_end_matches('/');
            match trimmed.rsplit_once('/') {
                Some(("", _)) => Some("/".into()),
                Some((parent, _)) => Some(parent.to_owned()),
                None => Some("/".into()),
            }
        };
        FsDirsReply {
            path: base,
            parent,
            home: "/home/me".into(),
            ok: true,
            roots: Vec::new(),
            entries: vec![
                crate::protocol::FsDirEntry {
                    name: "raven".into(),
                    path: "/work/raven".into(),
                    ok: true,
                },
                crate::protocol::FsDirEntry {
                    name: "notes".into(),
                    path: "/work/notes".into(),
                    ok: true,
                },
            ],
        }
    }

    pub(super) fn demo_project_reply(dir: &str) -> ProjectSkillsReply {
        ProjectSkillsReply {
            project_dir: dir.into(),
            project_skills_enabled: true,
            project_skills: vec![
                ExtSkill {
                    name: "proj-lint".into(),
                    description: "Repository lint skill".into(),
                    source: "project".into(),
                    path: format!("{dir}/.agents/skills/proj-lint/SKILL.md"),
                    always: false,
                    hub: false,
                    hub_id: String::new(),
                    blocked: false,
                },
                ExtSkill {
                    name: "sql-style".into(),
                    description: "Project copy of the SQL style skill.".into(),
                    source: "project".into(),
                    path: format!("{dir}/.agents/skills/sql-style/SKILL.md"),
                    always: false,
                    hub: true,
                    hub_id: "sh-sql-style".into(),
                    blocked: false,
                },
            ],
        }
    }

    pub(super) fn demo_mcp_detail() -> McpDetailInfo {
        McpDetailInfo {
            known: true,
            fields: Vec::new(),
            address: Some("https://example.invalid/mcp".into()),
            tools: vec!["list_issues".into(), "get_pr".into()],
        }
    }

    pub(super) fn demo_skill_detail(name: &str, project_dir: Option<&str>) -> SkillDetail {
        let path = match project_dir {
            Some(dir) => format!("{dir}/.agents/skills/{name}/SKILL.md"),
            None => format!("/skills/{name}/SKILL.md"),
        };
        SkillDetail {
            info: crate::protocol::SkillDetailInfo {
                name: name.into(),
                description: "Skill details".into(),
                path,
                body: format!("---\nname: {name}\n---\n# {name}\n\nSkill details."),
                files: vec!["SKILL.md".into(), "notes.md".into()],
                ..Default::default()
            },
        }
    }
}

impl State {
    pub(super) fn demo_task_record(&self, req: &NodeRead) -> NodeRecord {
        if let Some(n) = self
            .dag_node
            .as_ref()
            .filter(|n| n.node == req.node && n.run_id == req.task)
        {
            let mut record = NodeRecord::from_dag(n.clone());
            if let Some(text) = &n.output {
                record.messages.push(SubagentMessage {
                    role: "assistant".into(),
                    text: text.clone(),
                    ..Default::default()
                });
            }
            return record;
        }
        NodeRecord {
            prompt: Some("Read the release notes.".into()),
            messages: vec![SubagentMessage {
                role: "assistant".into(),
                text: "The notes name version 1.4.".into(),
                tool_calls: vec![crate::protocol::SubagentToolCall {
                    name: "edit_file".into(),
                    arguments: r#"{"path":"notes.md","old_text":"1.3","new_text":"1.4"}"#.into(),
                    ..Default::default()
                }],
                ..Default::default()
            }],
            ..Default::default()
        }
    }

    pub fn open_demo_graph(&mut self) {
        let Some(graph) = &self.dag_snapshot else {
            return;
        };
        self.task_rows
            .retain(|r| r.kind != "dag" || r.id != graph.run_id);
        self.open_task_row(TaskRow {
            id: graph.run_id.clone(),
            kind: "dag".into(),
            task_summary: graph.task_summary.clone(),
            status: if graph.finalized {
                "completed"
            } else {
                "running"
            }
            .into(),
            nodes: graph
                .files
                .iter()
                .map(|n| TaskNode {
                    node_id: n.node.clone(),
                    agent: n.subagent.clone(),
                    status: n.status.clone(),
                    depends_on: n.depends_on.clone(),
                    instance: n.instance.clone(),
                    started_at: n.started_at,
                    ended_at: n.ended_at,
                    node_summary: n.node_summary.clone(),
                    prompt_template: n.prompt_template.clone(),
                    inputs: n.inputs.clone(),
                    selected_routes: n.selected_routes.clone(),
                    ..Default::default()
                })
                .collect(),
            ..Default::default()
        });
    }
}
