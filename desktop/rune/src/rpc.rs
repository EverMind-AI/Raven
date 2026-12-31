//! JSON-RPC client shared by the native and browser gateway transports.

use std::collections::VecDeque;

use rune::Pixels;
use serde::Deserialize;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use tokio::sync::{mpsc, oneshot};

use crate::app::{
    Action, AskKind, ChannelQrPhase, Command, DEFAULT_PERMISSION, DEFAULT_UPGRADE_COMMAND,
    ExportFault, ExportRefusal, MEMORY_PAGE_SIZE, MachineConnectKind, MachineConnectStopped,
    Outcome, PERMISSION_TIERS, TemplateEntry, Update, role_everos_section, role_name,
    role_stated_tags,
};
use crate::protocol::{
    AgentBuild, AgentInstallReply, AgentMenu, AgentPluginList, AgentTest, AgentWrite, ApprovalList,
    ApprovalResult, AskResult, BoardReply, BrowserFrameReply, BrowserState, BrowserTabsReply,
    BugReportItemResult, BugReportOk, BugReportProbe, BugReportStart, BugReportStatus, Cancelled,
    ChannelsConfigure, ChannelsQrReply, ChannelsStatus, ConfigGet, ConfigSet,
    CredentialPendingReply, CronDeleted, CronEnabled, CronList, CronRun, CronRuns, CronSaved,
    DagGet, DagNodeReply, DagRunList, Decision, DeckTemplatePagesReply, DeckTemplatePickReply,
    DeckTemplatesListReply, DeliverablesList, EverosRoles, ExtAgentRows, ExtList, FsDirsReply,
    FsList, FsOkReply, FsPickDirReply, FsRead, FsUpload, HubDetail, HubInstallResult,
    HubSearchResult, HubStats, ImportRun, ImportScan, ImportStatus, ImportStop,
    ImportedUploadReply, InputHistoryList, KnowledgeBaseReply, KnowledgeBases,
    KnowledgeChunksReply, KnowledgeDocumentReply, KnowledgeDocuments, KnowledgeFolderReply,
    KnowledgeFolders, KnowledgePagesReply, KnowledgeSearch, KnowledgeStatus, MachineAdded,
    MachineInstallStarted, MachineProblems, MachineRemoved, MachineRows, MachinesLocalKeysReply,
    MemoryApplyRuntime, MemoryCloudProbe, MemoryList, MemoryLocalStart, MemoryStats,
    MemorySwitchStatus, ModelCheckKey, ModelDisconnect, ModelFetchModelsReply, ModelOptions,
    ModelSaveKey, OauthLoginReply, PlugReply, PlughubDetailReply, ProjectSkillsReply,
    ProviderKeyReply, Push, Remedy, Sent, Session, SessionArchive, SessionBranch, SessionCleared,
    SessionCompressed, SessionDelete, SessionEffortReply, SessionExport, SessionKnowledge,
    SessionList, SessionModeReply, SessionOpen, SessionPinned, SessionSearch, SessionTitle,
    SettingsGet, SettingsSet, SettingsUsage, SetupStatus, SkillDetail, SkillhubRemoveReply,
    SubagentContext, SubagentInstanceCreateReply, SubagentInstanceForgetReply,
    SubagentInstanceModeReply, SubagentInstanceModelReply, SubagentInstanceTurnsReply,
    SubagentInstancesReply, SubagentPresetsReply, SubagentStopReply, Subscription, SystemUpgrade,
    SystemVersion, TaskBoardReply, TaskBoards, TaskList, TrajectoryBlockReply,
    TrajectoryChangesReply, TrajectoryDetail, TrajectoryExportJob, TrajectoryExportStatus,
    TrajectoryList, TrajectoryState, TrajectoryTurns, parse_board_reply,
};

/// What the host said about itself at the handshake.
pub struct HostHello {
    pub capabilities: Vec<String>,
    pub platform: String,
}

fn probe_from_fetch(reply: &ModelFetchModelsReply) -> crate::protocol::ConnectProbe {
    if reply.status == "ok" {
        crate::protocol::ConnectProbe {
            ok: true,
            status: "valid".into(),
            models_count: Some(
                reply
                    .models
                    .iter()
                    .filter(|model| model.source == "live")
                    .count() as u64,
            ),
            refused: false,
            ..Default::default()
        }
    } else {
        crate::protocol::ConnectProbe {
            ok: false,
            status: reply.status.clone(),
            error: reply.error.clone(),
            refused: reply.refused,
            ..Default::default()
        }
    }
}

/// The tools the reader switched off, as the config holds them.
fn disabled_tools(settings: &serde_json::Map<String, Value>) -> Vec<String> {
    settings
        .get("tools")
        .and_then(|tools| tools.get("disabledTools"))
        .and_then(Value::as_array)
        .map(|list| {
            list.iter()
                .filter_map(|value| value.as_str().map(str::to_owned))
                .collect()
        })
        .unwrap_or_default()
}

#[derive(Debug)]
pub enum Failure {
    Connection(&'static str),
    Protocol(&'static str),
    Rejected {
        method: &'static str,
        code: i64,
        /// The server's own sentence about the refusal, when it sent one.
        detail: String,
        data: Value,
        /// The command the reader can run by hand, when the refusal named
        /// one.
        command: Command,
        /// The fix the server classified for this refusal, when it named one.
        remedy: Option<Remedy>,
    },
    Download(String),
}

impl Failure {
    pub(crate) fn picture(status: Option<u16>) -> Self {
        let key = match status {
            Some(403) => "gui.ws.file_denied",
            Some(404) => "gui.ws.file_gone",
            Some(413) => "gui.ws.file_big",
            _ => "gui.ws.img_broken",
        };
        Self::Download(shared_or(key, "This picture could not be drawn here."))
    }

    pub(crate) fn page() -> Self {
        Self::Download(shared_or(
            "gui.ws.render_failed",
            "This file could not be rendered as a PDF.",
        ))
    }

    pub fn remedy(&self) -> Option<&Remedy> {
        match self {
            Self::Rejected { remedy, .. } => remedy.as_ref(),
            _ => None,
        }
    }

    fn data(&self) -> Option<&Value> {
        match self {
            Self::Rejected { data, .. } => Some(data),
            _ => None,
        }
    }

    fn code(&self) -> Option<i64> {
        match self {
            Self::Rejected { code, .. } => Some(*code),
            _ => None,
        }
    }

    fn answered(&self) -> bool {
        self.code().is_some_and(|code| code != -1)
    }

    pub fn message(&self) -> String {
        let message = match self {
            Self::Connection(message) | Self::Protocol(message) => (*message).into(),
            Self::Download(message) => message.clone(),
            Self::Rejected {
                method: "turn.send",
                code: -32003,
                ..
            } => "A turn is already running in this session.".into(),
            Self::Rejected {
                method: "turn.send",
                code: -32008,
                ..
            } => "The gateway needs a configured model. Set one up in Raven and try again.".into(),
            Self::Rejected {
                method: "config.set",
                code: -32008,
                ..
            } => {
                "That provider has no usable key yet. Add one in Settings before switching models."
                    .into()
            }
            Self::Rejected {
                method: "fs.list" | "fs.read",
                code: -32011,
                ..
            } => {
                "The workspace folder is not ready yet. Run a turn in this session, then reopen Workspace."
                    .into()
            }
            Self::Rejected {
                method: "fs.upload",
                code: -32602,
                ..
            } => "The gateway refused the upload; the file may be empty, too large, or unreadable."
                .into(),
            Self::Rejected {
                method: "session.clear" | "session.compress",
                code: -32003,
                ..
            } => "Stop the running turn before clearing or compressing.".into(),
            Self::Rejected { method, code, .. }
                if method.starts_with("bugreport.") || method.starts_with("trajectory.export") =>
            {
                match *code {
                    -32020 => "Trajectory recording is off on this gateway.".into(),
                    -32024 => "That export or report is gone. Start a new one.".into(),
                    -32025 => "Too many exports or reports are running; wait for one to finish."
                        .into(),
                    -32026 => "This gateway has no bug report receiver configured.".into(),
                    -32027 => {
                        "Linked items were given different decisions; decide them together.".into()
                    }
                    -32028 => "The report moved to another phase; refresh its status.".into(),
                    -32602 => {
                        "The gateway refused the selection; some turns may not belong to this session."
                            .into()
                    }
                    _ => crate::i18n::fill(
                        "The gateway refused {method} ({code}).",
                        &[("method", method), ("code", &code.to_string())],
                    ),
                }
            }
            Self::Rejected {
                method,
                code,
                detail,
                ..
            } => {
                if detail.is_empty() {
                    crate::i18n::fill(
                        "The gateway refused {method} ({code}).",
                        &[("method", method), ("code", &code.to_string())],
                    )
                } else {
                    detail.clone()
                }
            }
        };
        crate::i18n::localize(message)
    }
}

fn workspace_open_failure(error: &Failure) -> String {
    if let Failure::Rejected { code, detail, .. } = error
        && *code != -32011
    {
        if detail.starts_with("not a file") {
            return shared_or("gui.ws.file_gone", "That file is no longer there.");
        }
        if detail.contains("escapes workspace") || detail.contains("state directory") {
            return shared_or(
                "gui.ws.file_denied",
                "Raven is confined to the workspace, so this file cannot be opened here.",
            );
        }
    }
    let detail = error.message();
    crate::i18n::shared_fill("gui.ws.open_fail", &[("err", &detail)])
}

fn invalid_selection(failure: &Failure) -> Vec<(String, String)> {
    let Some(data) = failure.data() else {
        return Vec::new();
    };
    if failure.code() != Some(-32602) {
        return Vec::new();
    }
    if data.get("reason").and_then(Value::as_str) != Some("invalid_selection") {
        return Vec::new();
    }
    data.get("invalid")
        .and_then(Value::as_array)
        .map(|rows| {
            rows.iter()
                .filter_map(|row| {
                    let trace_id = row.get("trace_id").and_then(Value::as_str)?;
                    let why = row.get("why").and_then(Value::as_str)?;
                    Some((trace_id.to_owned(), why.to_owned()))
                })
                .collect()
        })
        .unwrap_or_default()
}

fn id_list(failure: &Failure) -> Vec<String> {
    failure
        .data()
        .and_then(|data| data.get("item_ids"))
        .and_then(Value::as_array)
        .map(|rows| {
            rows.iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}

fn report_state_reason(failure: &Failure) -> Option<String> {
    if failure.code() != Some(-32028) {
        return None;
    }
    failure
        .data()
        .and_then(|data| data.get("reason"))
        .and_then(Value::as_str)
        .map(str::to_owned)
}

fn export_fault(failure: &Failure, flow_report: bool) -> ExportFault {
    if failure.code() == Some(-32025) {
        return if flow_report {
            ExportFault::ReportLimit
        } else {
            ExportFault::Limit
        };
    }
    if failure.code() == Some(-32020) {
        return ExportFault::Disabled;
    }
    if failure.code() == Some(-32026) {
        return ExportFault::Unavailable;
    }
    if failure.code() == Some(-32024) {
        return if flow_report {
            ExportFault::ReportGone
        } else {
            ExportFault::Gone
        };
    }
    ExportFault::Error(failure.message())
}

pub type Result<T> = std::result::Result<T, Failure>;

/// The command a refusal names: its own, none at all, or nothing said, which
/// leaves the default still the right one.
fn refusal_command(data: &Value) -> Command {
    match data.get("command") {
        Some(Value::String(text)) => Command::Named(text.clone()),
        Some(Value::Null) => Command::None,
        _ => Command::Default,
    }
}

fn refusal_remedy(data: &Value) -> Option<Remedy> {
    serde_json::from_value::<Remedy>(data.get("remedy")?.clone())
        .ok()
        .filter(|remedy| remedy.known_kind().is_some())
}

const UPLOAD_MAX_BYTES: usize = 100 * 1024 * 1024;

fn base64_decoded_len(value: &str) -> usize {
    let text = value.trim();
    let pad = if text.ends_with("==") {
        2
    } else if text.ends_with('=') {
        1
    } else {
        0
    };
    (text.len() / 4) * 3 - pad
}

fn decode_data_url_image(value: &str) -> Option<(u32, u32, Vec<u8>)> {
    let (_, encoded) = value.split_once(',')?;
    decode_base64_image(encoded)
}

fn decode_browser_jpeg(data: &str) -> Option<(u32, u32, Vec<u8>)> {
    decode_base64_image(data)
}

fn decode_base64_image(data: &str) -> Option<(u32, u32, Vec<u8>)> {
    use base64::Engine;
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(data)
        .ok()?;
    decode_image_bytes(&bytes)
}

/// Draw whatever picture the bytes hold. The format is read off the bytes,
/// so a sign-in code sent as a PNG is drawn like any other picture.
/// A value as a query parameter: the characters a path may hold,
/// encoded.
fn encode_query(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for byte in value.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(byte as char)
            }
            _ => out.push_str(&format!("%{byte:02X}")),
        }
    }
    out
}

pub(crate) fn decode_image_bytes(bytes: &[u8]) -> Option<(u32, u32, Vec<u8>)> {
    let decoded = image::load_from_memory(bytes).ok()?;
    let rgba = decoded.to_rgba8();
    let (width, height) = rgba.dimensions();
    Some((width, height, rgba.into_raw()))
}

#[derive(serde::Deserialize)]
struct BinaryFrameHead {
    #[serde(default)]
    url: Option<String>,
    #[serde(default)]
    title: Option<String>,
    #[serde(default)]
    loading: Option<bool>,
    #[serde(default)]
    vw: Option<u32>,
    #[serde(default)]
    vh: Option<u32>,
}

fn decode_binary_browser_frame(bytes: &[u8]) -> Option<BrowserFramePacket> {
    if bytes.len() < 8 || &bytes[..4] != b"RVF1" {
        return None;
    }
    let header_len = u32::from_be_bytes([bytes[4], bytes[5], bytes[6], bytes[7]]) as usize;
    let start = 8usize.checked_add(header_len)?;
    if bytes.len() <= start {
        return None;
    }
    let head: BinaryFrameHead = serde_json::from_slice(&bytes[8..start]).ok()?;
    Some(BrowserFramePacket {
        url: head.url,
        title: head.title,
        loading: head.loading,
        vw: head.vw,
        vh: head.vh,
        jpeg: bytes[start..].to_vec(),
    })
}

/// What the gateway said about a channel, and whether the reader has to act
/// on it. Switching a channel off is done the moment the config says so, and
/// an answer nobody gave is the next-launch case rather than a refusal;
/// anything else that did not start is a reason the reader has to see where
/// they are.
/// A channel write the gateway refused to bring up, in the shared words the
/// web client gives each refusal outcome.
fn channel_refusal(reply: &ChannelsConfigure, enabling: bool) -> Option<String> {
    let outcome = reply.outcome.as_deref().unwrap_or("");
    if !enabling || outcome.is_empty() || matches!(outcome, "unreachable" | "started" | "already") {
        return None;
    }
    let said = match outcome {
        "missing_dep" => crate::i18n::shared("gui.conn.out_missing_dep")
            .unwrap_or_else(|| "Its package is not installed.".into()),
        "bad_config" => crate::i18n::shared("gui.conn.out_bad_config")
            .unwrap_or_else(|| "The gateway refused its settings; its log names the field.".into()),
        "deny_all" => crate::i18n::shared("gui.conn.out_deny_all")
            .unwrap_or_else(|| "Its allow-list is empty, so it would let nobody in.".into()),
        other => crate::i18n::shared_fill("gui.conn.out_refused", &[("outcome", other)]),
    };
    Some(match reply.detail.as_deref() {
        Some(detail) if !detail.is_empty() => {
            crate::i18n::fill("{a} {b}", &[("a", &said), ("b", detail)])
        }
        _ => said,
    })
}

/// The channel's display name, as the catalogue names it.
fn channel_name_text(name: &str) -> String {
    crate::i18n::shared(&format!("gui.chan.{name}")).unwrap_or_else(|| name.to_owned())
}

#[allow(async_fn_in_trait)]
pub enum WireMessage {
    Text(String),
    Binary(Vec<u8>),
}

/// One page of a rendered document, read from the gateway's file route.
#[derive(Default)]
pub struct PreviewPage {
    pub pages: Option<u32>,
    pub image: Option<Pixels>,
    pub error: Option<String>,
    pub gone: bool,
}

impl PreviewPage {
    pub(crate) fn refused(status: u16, pages: Option<u32>, detail: &str) -> Self {
        if status == 404 {
            return Self {
                gone: true,
                ..Self::default()
            };
        }
        let detail = detail.trim();
        let error = if detail.is_empty() {
            format!("HTTP {status}")
        } else {
            crate::i18n::localize(detail.to_owned())
        };
        Self {
            pages,
            error: Some(error),
            ..Self::default()
        }
    }

    pub(crate) fn decode(pages: Option<u32>, bytes: &[u8]) -> Self {
        let image = decode_image_bytes(bytes)
            .map(|(width, height, rgba)| Pixels::from_rgba(width, height, rgba));
        let error = image.is_none().then(|| Failure::page().message());
        Self {
            pages,
            image,
            error,
            gone: false,
        }
    }
}

#[derive(Clone, Debug)]
pub struct BrowserFramePacket {
    pub url: Option<String>,
    pub title: Option<String>,
    pub loading: Option<bool>,
    pub vw: Option<u32>,
    pub vh: Option<u32>,
    pub jpeg: Vec<u8>,
}

/// What the upgrade helper reports on the gateway's port while it installs.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct UpgradeStatus {
    pub phase: String,
    pub done: f64,
    pub total: f64,
    pub rate: f64,
    pub message: Option<String>,
}

/// What a HEAD request against the gateway root says about the restart.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RootProbe {
    Ready,
    Unauthorized,
    Unavailable,
    Unreachable,
}

pub fn parse_upgrade_status(body: &str) -> Option<UpgradeStatus> {
    #[derive(Deserialize)]
    struct Wire {
        #[serde(default)]
        upgrading: bool,
        #[serde(default)]
        phase: String,
        #[serde(default)]
        done: f64,
        #[serde(default)]
        total: f64,
        #[serde(default)]
        rate: f64,
        #[serde(default)]
        message: Option<String>,
    }
    let wire: Wire = serde_json::from_str(body).ok()?;
    wire.upgrading.then(|| UpgradeStatus {
        phase: wire.phase,
        done: wire.done,
        total: wire.total,
        rate: wire.rate,
        message: wire.message,
    })
}

fn shared_or(key: &str, fallback: &str) -> String {
    crate::i18n::shared(key).unwrap_or_else(|| fallback.to_owned())
}

pub fn describe_upgrade_status(status: &UpgradeStatus) -> (String, Option<f32>) {
    if status.phase == "downloading" {
        let mib = |n: f64| format!("{:.1}", n / 1_048_576.0);
        let amount = if status.total > 0.0 {
            format!("{} / {} MiB", mib(status.done), mib(status.total))
        } else {
            format!("{} MiB", mib(status.done))
        };
        let rate = if status.rate > 0.0 {
            let speed = if status.rate >= 1_048_576.0 {
                format!("{:.1} MB/s", status.rate / 1_048_576.0)
            } else {
                format!("{} KB/s", (status.rate / 1024.0).round() as i64)
            };
            format!(" \u{b7} {speed}")
        } else {
            String::new()
        };
        let progress = format!("{amount}{rate}");
        let text = crate::i18n::shared_fill("gui.upg.phase.download", &[("progress", &progress)]);
        let fraction = (status.total > 0.0).then(|| (status.done / status.total) as f32);
        return (text, fraction);
    }
    if status.phase == "installing" {
        return (
            shared_or("gui.upg.phase.install", "Installing the new version..."),
            None,
        );
    }
    (shared_or("gui.upg.working", "Upgrading Raven..."), None)
}

#[derive(Clone, Debug, PartialEq)]
pub enum WatchStep {
    Wait(u64),
    Measure {
        text: String,
        progress: Option<f32>,
        moved: bool,
        wait: u64,
    },
    Done,
    Failed {
        text: String,
        detail: String,
    },
}

/// The upgrade watcher's timing and progress rules, kept apart from the
/// network so the ceiling and phase transitions can be exercised directly.
pub struct UpgradeWatch {
    t0: u64,
    moved: Option<u64>,
    last: Option<(String, f64)>,
    helper_seen: bool,
}

impl UpgradeWatch {
    pub const FIRST_DELAY_MS: u64 = 2500;
    pub const CEILING_MS: u64 = 20 * 60 * 1000;

    pub fn new(t0: u64) -> Self {
        Self {
            t0,
            moved: None,
            last: None,
            helper_seen: false,
        }
    }

    pub fn tick(
        &mut self,
        now: u64,
        status: Option<UpgradeStatus>,
        root: Option<RootProbe>,
    ) -> WatchStep {
        if now.saturating_sub(self.moved.unwrap_or(self.t0)) > Self::CEILING_MS {
            return WatchStep::Failed {
                text: shared_or("gui.upg.failed", "The upgrade did not finish"),
                detail: shared_or(
                    "gui.upg.gave_up",
                    "It has been 20 minutes with no answer from Raven.",
                ),
            };
        }
        if let Some(status) = status {
            self.helper_seen = true;
            let moved = match &self.last {
                Some((phase, done)) => *phase != status.phase || status.done > *done,
                None => true,
            };
            if moved {
                self.moved = Some(now);
                self.last = Some((status.phase.clone(), status.done));
            }
            if status.phase == "failed" {
                return WatchStep::Failed {
                    text: shared_or("gui.upg.failed", "The upgrade did not finish"),
                    detail: status.message.unwrap_or_default(),
                };
            }
            let (text, progress) = describe_upgrade_status(&status);
            return WatchStep::Measure {
                text,
                progress,
                moved,
                wait: 1000,
            };
        }
        match root.unwrap_or(RootProbe::Unreachable) {
            RootProbe::Ready => WatchStep::Done,
            RootProbe::Unauthorized => WatchStep::Failed {
                text: shared_or(
                    "gui.upg.reauth",
                    "Raven restarted but this page is no longer signed in. Reopen Raven.",
                ),
                detail: String::new(),
            },
            RootProbe::Unavailable | RootProbe::Unreachable => {
                if self.helper_seen {
                    WatchStep::Measure {
                        text: shared_or("gui.upg.phase.restart", "Restarting Raven..."),
                        progress: None,
                        moved: false,
                        wait: 1500,
                    }
                } else {
                    WatchStep::Wait(1500)
                }
            }
        }
    }
}

#[allow(async_fn_in_trait)]
pub trait Wire {
    async fn send_text(&mut self, text: String) -> Result<()>;
    async fn recv_message(&mut self) -> Result<WireMessage>;
    async fn download(&mut self, _url: &str, _file_name: &str) -> Result<String> {
        Err(Failure::Download(
            "Downloads are not supported on this transport.".into(),
        ))
    }
    async fn fetch_knowledge_text(&mut self, _url: &str) -> Result<Option<String>> {
        Ok(None)
    }
    /// Read one picture the gateway draws. A page of a document is one.
    async fn fetch_image(&mut self, _url: &str) -> Result<Option<Pixels>> {
        Err(Failure::picture(None))
    }
    /// Read one rendered page of a document: the picture, the page count the
    /// gateway reported, or why the page could not be drawn.
    async fn fetch_page(&mut self, _url: &str) -> Result<PreviewPage> {
        Err(Failure::page())
    }
    /// Read the upgrade helper's progress report on the gateway's port.
    async fn upgrade_status(&mut self) -> Option<UpgradeStatus> {
        None
    }
    /// Probe the gateway root to tell an upgraded server from a helper.
    async fn probe_root(&mut self) -> RootProbe {
        RootProbe::Unreachable
    }
}

const RPC_TIMEOUT: &str = "The gateway did not answer in time.";

#[cfg(not(target_arch = "wasm32"))]
async fn with_timeout<F: std::future::Future>(seconds: u64, future: F) -> Result<F::Output> {
    tokio::time::timeout(std::time::Duration::from_secs(seconds), future)
        .await
        .map_err(|_| Failure::Connection(RPC_TIMEOUT))
}

#[cfg(target_arch = "wasm32")]
async fn with_timeout<F: std::future::Future>(seconds: u64, future: F) -> Result<F::Output> {
    use futures_util::future::{Either, select};
    let timer = gloo_timers::future::TimeoutFuture::new((seconds * 1000) as u32);
    match select(std::pin::pin!(future), std::pin::pin!(timer)).await {
        Either::Left((output, _)) => Ok(output),
        Either::Right(_) => Err(Failure::Connection(RPC_TIMEOUT)),
    }
}

#[cfg(not(target_arch = "wasm32"))]
async fn delay_ms(ms: u64) {
    tokio::time::sleep(std::time::Duration::from_millis(ms)).await;
}

#[cfg(target_arch = "wasm32")]
async fn delay_ms(ms: u64) {
    gloo_timers::future::TimeoutFuture::new(ms.min(u32::MAX as u64) as u32).await;
}

const BACKGROUND_LIMIT: usize = 16;

fn route_push(
    push: Push,
    session: Option<&str>,
    subscription: Option<&str>,
    background: &VecDeque<(String, String)>,
) -> Option<Update> {
    Some(match push {
        Push::BrowserFavicon { origin, png } => {
            let (w, h, rgba) = decode_base64_image(&png)?;
            Update::BrowserFavicon {
                origin,
                pixels: Pixels::from_rgba(w, h, rgba),
            }
        }
        Push::McpStatus(server) => Update::McpStatus(server),
        Push::BrowserFrame(frame) => Update::BrowserFrame {
            url: frame.url,
            title: frame.title,
            loading: frame.loading,
            frame: frame.jpeg.as_deref().and_then(decode_browser_jpeg),
        },
        Push::MemoryHealth { ok, error } => Update::MemoryHealth {
            fault: ok == Some(false),
            error,
        },
        Push::UpdateAvailable { latest_version } => Update::UpdateAvailable { latest_version },
        Push::Event {
            event: crate::protocol::TurnEvent::Other(_),
            ..
        } => return None,
        Push::Event {
            subscription_id,
            event,
        } => {
            let owner = if Some(subscription_id.as_str()) == subscription {
                session?
            } else {
                &background
                    .iter()
                    .find(|(_, sub)| sub == &subscription_id)?
                    .0
            };
            Update::SessionEvent {
                session: owner.to_owned(),
                event,
            }
        }
        Push::ClarifyClosed { request_id, .. } => Update::ClarifyClosed(request_id),
        Push::Clarify(mut request) => {
            if request.conversation_id.is_empty() {
                request.conversation_id = session?.to_owned();
            }
            Update::Clarify(Box::new(request))
        }
        _ if session.is_none() => return None,
        Push::Approval(approval) => Update::Approval(approval),
        Push::ApprovalClosed {
            approval_id,
            reason,
        } => Update::ApprovalClosed {
            id: approval_id,
            reason,
        },
        Push::Credential(request) => Update::Credential(Box::new(request)),
        Push::CredentialClosed { request_id, .. } => Update::CredentialClosed(request_id),
        Push::Confirm(request) => Update::Confirm(Box::new(request)),
        _ => return None,
    })
}

struct LiveRoute<'a> {
    session: Option<String>,
    subscription: Option<String>,
    notify: &'a dyn Fn(Update),
}

struct LateConnect {
    id: u64,
    generation: u64,
    kind: MachineConnectKind,
    name: String,
    method: &'static str,
}

enum ConnectWait<T> {
    Answered(Result<T>),
    Stopped {
        stopped: MachineConnectStopped,
        late_id: u64,
    },
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum StopAnswer {
    Stopped,
    Nothing,
    Unknown,
}

pub struct Rpc<'a, W> {
    wire: W,
    background: VecDeque<(String, String)>,
    live: Option<LiveRoute<'a>>,
    request_id: u64,
    favicons: VecDeque<(Option<u64>, String)>,
    late_connect: Option<LateConnect>,
    late_reply: Option<(LateConnect, Value)>,
    pub buffered: Vec<Push>,
    pub buffered_frames: Vec<BrowserFramePacket>,
}

pub enum Incoming {
    Message(Value),
    Frame(BrowserFramePacket),
}

impl<W: Wire> Rpc<'_, W> {
    pub fn new(wire: W) -> Self {
        Self {
            wire,
            background: VecDeque::new(),
            live: None,
            request_id: 0,
            favicons: VecDeque::new(),
            late_connect: None,
            late_reply: None,
            buffered: Vec::new(),
            buffered_frames: Vec::new(),
        }
    }

    fn track_late_connect(&mut self, meta: LateConnect) {
        self.late_connect = Some(meta);
    }

    fn capture_late_reply(&mut self, reply: &Value) -> bool {
        let Some(meta) = self.late_connect.as_ref() else {
            return false;
        };
        if reply.get("id").and_then(Value::as_u64) != Some(meta.id) {
            return false;
        }
        let meta = self.late_connect.take().expect("checked above");
        self.late_reply = Some((meta, reply.clone()));
        true
    }

    fn take_late_reply(&mut self) -> Option<(LateConnect, Value)> {
        self.late_reply.take()
    }

    pub async fn download(&mut self, url: &str, file_name: &str) -> Result<String> {
        self.wire.download(url, file_name).await
    }

    pub async fn fetch_image(&mut self, url: &str) -> Result<Option<Pixels>> {
        self.wire.fetch_image(url).await
    }

    pub async fn fetch_page(&mut self, url: &str) -> Result<PreviewPage> {
        self.wire.fetch_page(url).await
    }

    pub async fn upgrade_status(&mut self) -> Option<UpgradeStatus> {
        self.wire.upgrade_status().await
    }

    pub async fn probe_root(&mut self) -> RootProbe {
        self.wire.probe_root().await
    }

    /// The handshake, and what the host says about itself: the capabilities
    /// it announces are the rows a reader is offered, and its platform names
    /// the file manager a file is shown in.
    pub async fn hello(&mut self, surface: &'static str) -> Result<HostHello> {
        let reply: Value = self
            .call::<Value>(
                "system.hello",
                json!({
                    "client_version": env!("CARGO_PKG_VERSION"),
                    "surface": surface,
                    "client_capabilities": ["task-board-delta-v1"]
                }),
            )
            .await?;
        Ok(HostHello {
            capabilities: reply
                .get("server_capabilities")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(|item| item.as_str().map(str::to_owned))
                        .collect()
                })
                .unwrap_or_default(),
            platform: reply
                .get("platform")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_owned(),
        })
    }

    pub async fn receive(&mut self) -> Result<Incoming> {
        loop {
            match self.wire.recv_message().await? {
                WireMessage::Text(text) => {
                    return serde_json::from_str(&text)
                        .map(Incoming::Message)
                        .map_err(|_| Failure::Protocol("The gateway sent an invalid RPC frame."));
                }
                WireMessage::Binary(bytes) => {
                    if let Some(frame) = decode_binary_browser_frame(&bytes) {
                        return Ok(Incoming::Frame(frame));
                    }
                }
            }
        }
    }

    pub async fn call<T: DeserializeOwned>(
        &mut self,
        method: &'static str,
        params: Value,
    ) -> Result<T> {
        self.call_within(method, params, 20).await
    }

    /// A call the gateway may take as long as its own bound: a test asks the
    /// agent itself, and a switch asks whether it answers.
    pub async fn call_within<T: DeserializeOwned>(
        &mut self,
        method: &'static str,
        params: Value,
        seconds: u64,
    ) -> Result<T> {
        with_timeout(seconds, async {
            let id = self.send_request(method, params).await?;
            self.wait_for(method, id).await
        })
        .await?
    }

    async fn send_request(&mut self, method: &'static str, params: Value) -> Result<u64> {
        self.request_id += 1;
        let id = self.request_id;
        let frame = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        self.wire.send_text(frame.to_string()).await?;
        Ok(id)
    }

    // Icons ride the existing socket without holding up navigation or input.
    async fn request_favicons(&mut self, tabs: &[crate::protocol::BrowserTab]) -> Result<()> {
        for origin in tabs.iter().filter_map(|tab| tab.web_origin()).take(64) {
            if self.favicons.iter().any(|(_, seen)| seen == origin) {
                continue;
            }
            let id = self
                .send_request("browser.favicon", json!({"url": origin}))
                .await?;
            self.favicons.push_back((Some(id), origin.to_owned()));
            if self.favicons.len() > 64 {
                self.favicons.pop_front();
            }
        }
        Ok(())
    }

    fn background_message(&mut self, reply: Value) -> Option<Push> {
        if let Some(id) = reply["id"].as_u64() {
            let (pending, origin) = self.favicons.iter_mut().find(|(key, _)| *key == Some(id))?;
            *pending = None;
            let result = &reply["result"];
            if result["origin"] != *origin || result["found"] != true {
                return None;
            }
            return Some(Push::BrowserFavicon {
                origin: origin.clone(),
                png: result["png"].as_str()?.to_owned(),
            });
        }
        serde_json::from_value(reply).ok()
    }

    async fn test_agent(
        &mut self,
        name: &str,
        source: &str,
        mut cancel: oneshot::Receiver<()>,
    ) -> Result<AgentTest> {
        if cancel.try_recv().is_ok() {
            return Ok(AgentTest {
                ok: false,
                detail: String::new(),
                cancelled: true,
            });
        }
        with_timeout(180, async {
            let id = self
                .send_request("subagents.test", json!({"name": name, "source": source}))
                .await?;
            // The action queue is blocked on this test. Send Stop on the same
            // socket and let the original verdict settle a race with completion.
            tokio::select! {
                biased;
                reply = self.wait_for("subagents.test", id) => return reply,
                Ok(()) = cancel => {
                    self.send_request("subagents.test_cancel", json!({"name": name})).await?;
                }
            }
            self.wait_for("subagents.test", id).await
        })
        .await?
    }

    async fn wait_reply_any(
        &mut self,
        targets: &[(u64, &'static str)],
    ) -> Result<(usize, Result<Value>)> {
        loop {
            match self.receive().await? {
                Incoming::Message(mut reply) => {
                    if let Some(id) = reply["id"].as_u64()
                        && let Some(index) = targets.iter().position(|(wanted, _)| *wanted == id)
                    {
                        let method = targets[index].1;
                        if let Some(code) = reply["error"]["code"].as_i64() {
                            let detail = reply["error"]["data"]["detail"]
                                .as_str()
                                .unwrap_or_default()
                                .to_owned();
                            let command = refusal_command(&reply["error"]["data"]);
                            let remedy = refusal_remedy(&reply["error"]["data"]);
                            let data = reply["error"]["data"].clone();
                            return Ok((
                                index,
                                Err(Failure::Rejected {
                                    method,
                                    code,
                                    detail,
                                    data,
                                    command,
                                    remedy,
                                }),
                            ));
                        }
                        let result = serde_json::from_value(reply["result"].take()).map_err(|_| {
                            Failure::Protocol("The gateway returned an invalid RPC result.")
                        });
                        return Ok((index, result));
                    }
                    if self.capture_late_reply(&reply) {
                        continue;
                    }
                    if let Some(push) = self.background_message(reply) {
                        if let Some(route) = &self.live {
                            if let Some(update) = route_push(
                                push,
                                route.session.as_deref(),
                                route.subscription.as_deref(),
                                &self.background,
                            ) {
                                (route.notify)(update);
                            }
                        } else if !matches!(push, Push::Other(_)) {
                            self.buffered.push(push);
                        }
                    }
                }
                Incoming::Frame(frame) => self.buffered_frames.push(frame),
            }
        }
    }

    async fn wait_for<T: DeserializeOwned>(&mut self, method: &'static str, id: u64) -> Result<T> {
        let (_, reply) = self.wait_reply_any(&[(id, method)]).await?;
        let value = reply?;
        serde_json::from_value(value)
            .map_err(|_| Failure::Protocol("The gateway returned an invalid RPC result."))
    }
}

fn instance_failure(error: &Failure, key: &str, fallback: &str) -> String {
    match error {
        Failure::Rejected { detail, .. } if !detail.trim().is_empty() => detail.clone(),
        Failure::Rejected { .. } => crate::i18n::shared(key).unwrap_or_else(|| fallback.to_owned()),
        _ => error.message(),
    }
}

fn agent_result<T>(reply: Result<T>) -> Result<std::result::Result<T, String>> {
    match reply {
        Ok(value) => Ok(Ok(value)),
        Err(error @ Failure::Rejected { .. }) => Ok(Err(error.message())),
        Err(error) => Err(error),
    }
}

pub struct Client<'a, W, F> {
    pub rpc: Rpc<'a, W>,
    pub current: &'a mut Option<Session>,
    pub subscription: Option<String>,
    pub notify: &'a F,
    pub ready: bool,
    /// The package the reader picked, kept so "import it anyway" can send
    /// it again without asking for the file a second time.
    pub last_import: Option<(String, String)>,
    /// Where the gateway serves its files: the origin it answered the
    /// handshake from.
    pub origin: String,
    /// Whether the last task board read asked for completed groups too.
    pub include_completed: bool,
}

impl<W: Wire, F: Fn(Update)> Client<'_, W, F> {
    /// Where the gateway serves one file: the picture a reader is looking at
    /// comes from there.
    fn file_url(&self, path: &str) -> String {
        self.file_url_for(path, None)
    }

    fn file_url_for(&self, path: &str, session: Option<&str>) -> String {
        let mut url = format!("{}/file?path={}", self.origin, encode_query(path));
        let session = session.or_else(|| self.current.as_ref().map(|entry| entry.id.as_str()));
        if let Some(session) = session {
            url.push_str(&format!("&session={}", encode_query(session)));
        }
        url
    }

    fn rendered_page_url_for(&self, path: &str, page: u32, session: Option<&str>) -> String {
        let mut url = self.file_url_for(path, session);
        url.push_str(&format!("&render=page&p={page}"));
        url
    }

    /// Send a session package to the host: the session it makes, or the one
    /// that was already there.
    async fn send_package(&mut self, name: String, content_b64: String, force: bool) {
        self.last_import = None;
        (self.notify)(Update::ImportUploading(name.clone()));
        match self.upload_imported(&name, &content_b64, force).await {
            Ok(reply) => {
                let duplicate = reply.status == "duplicate";
                if duplicate {
                    self.last_import = Some((name, content_b64));
                }
                (self.notify)(Update::Imported {
                    session_key: reply.session_key,
                    title: reply.title,
                    duplicate,
                });
            }
            Err(error) => {
                let reason = error
                    .data()
                    .and_then(|d| d.get("reason"))
                    .and_then(Value::as_str);
                let key = match (error.code(), reason) {
                    (Some(-32031), _) => "gui.imported.err_busy",
                    (Some(-32030), Some("too_large")) => "gui.imported.err_too_large",
                    (Some(-32030), Some("not_importable")) => "gui.imported.err_not_importable",
                    (Some(-32030), Some("unsupported_version")) => "gui.imported.err_version",
                    (Some(-32030), Some("transcript_too_large")) => "gui.imported.err_transcript",
                    (Some(-32030), _) => "gui.imported.err_invalid",
                    _ => "gui.imported.err_failed",
                };
                let message = error.message();
                let detail = error
                    .data()
                    .and_then(|d| d.get("detail"))
                    .and_then(Value::as_str)
                    .filter(|v| !v.is_empty())
                    .unwrap_or(&message);
                (self.notify)(Update::ImportFailed(crate::i18n::shared_fill(
                    key,
                    &[("name", &name), ("detail", detail)],
                )));
            }
        }
    }

    async fn upload_imported(
        &mut self,
        name: &str,
        content_b64: &str,
        force: bool,
    ) -> Result<ImportedUploadReply> {
        self.rpc
            .call(
                "imported.upload",
                json!({
                    "name": name,
                    "content_b64": content_b64,
                    "force": force
                }),
            )
            .await
    }

    async fn refresh(&mut self) -> Result<()> {
        let list: SessionList = self
            .rpc
            .call(
                "session.list",
                json!({"channels": ["tui", "cron", "imported"], "limit": 100}),
            )
            .await?;
        (self.notify)(Update::Sessions(list.sessions));
        Ok(())
    }

    fn take_subscription(&mut self, session: &str) -> Option<String> {
        let i = self
            .rpc
            .background
            .iter()
            .position(|(id, _)| id == session)?;
        self.rpc.background.remove(i).map(|(_, sub)| sub)
    }

    async fn unsubscribe(&mut self, subscription_id: String) -> Result<()> {
        match self
            .rpc
            .call::<Value>(
                "turn.unsubscribe",
                json!({"subscription_id":subscription_id}),
            )
            .await
        {
            Ok(_) | Err(Failure::Rejected { .. }) => Ok(()),
            Err(error) => Err(error),
        }
    }

    async fn forget_background(&mut self, session: &str) -> Result<()> {
        if let Some(sub) = self.take_subscription(session) {
            self.unsubscribe(sub).await?;
        }
        Ok(())
    }

    async fn activate(&mut self, session: &str, subscription: String) -> Result<()> {
        if let Some(old) = self.subscription.replace(subscription) {
            if let Some(previous) = self.current.as_ref().filter(|s| s.id != session) {
                self.rpc.background.push_back((previous.id.clone(), old));
            } else {
                self.unsubscribe(old).await?;
            }
        }
        if self.rpc.background.len() > BACKGROUND_LIMIT
            && let Some((key, sub)) = self.rpc.background.pop_front()
        {
            (self.notify)(Update::Evicted(key));
            self.unsubscribe(sub).await?;
        }
        Ok(())
    }

    async fn open(
        &mut self,
        mut session: Session,
        mut view: SessionOpen,
        restoring: bool,
    ) -> Result<()> {
        if view.session_id != session.id && !restoring {
            (self.notify)(Update::Failed(
                "This session is no longer available. Refresh the session list.".into(),
            ));
            return Ok(());
        }
        let sub: Option<Subscription> = match self
            .rpc
            .call("turn.subscribe", json!({"session_key": session.id}))
            .await
        {
            Ok(sub) => Some(sub),
            Err(error @ Failure::Rejected { .. }) => {
                let notice = crate::i18n::shared_fill(
                    "gui.op.subscribe_failed",
                    &[("detail", &error.message())],
                );
                (self.notify)(Update::Toast(notice));
                None
            }
            Err(error) => return Err(error),
        };
        if let Some(sub) = &sub
            && view.info.running
            && !sub.running
        {
            // The turn finished before this subscription existed, so its final reply is on disk.
            view = self.resume(&session.id).await?;
        }
        self.forget_background(&session.id).await?;
        if let Some(sub) = sub {
            self.activate(&session.id, sub.subscription_id).await?;
            session.running = sub.running;
        } else {
            let previous = self
                .current
                .as_ref()
                .filter(|entry| entry.id != session.id)
                .map(|entry| entry.id.clone());
            if let Some(old) = self.subscription.take() {
                if let Some(previous) = previous {
                    self.rpc.background.push_back((previous, old));
                } else {
                    self.unsubscribe(old).await?;
                }
            }
            session.running = view.info.running;
        }
        if let Some(title) = view.info.title {
            session.title = title;
        }
        *self.current = Some(session.clone());
        (self.notify)(Update::Opened {
            session: session.clone(),
            messages: view.messages,
            knowledge: view.info.knowledge_bases.clone(),
        });
        match self
            .rpc
            .call::<ApprovalList>("approval.pending", json!({"session_id": session.id}))
            .await
        {
            Ok(pending) => {
                for approval in pending.requests {
                    self.push(Push::Approval(approval));
                }
            }
            Err(Failure::Rejected { code: -32601, .. }) => {}
            Err(error) => return Err(error),
        }
        // The credential cards still open on the host, drawn again for a
        // session that was reopened: the turn is still stopped on them.
        match self
            .rpc
            .call::<CredentialPendingReply>("credential.pending", json!({"session_id": session.id}))
            .await
        {
            Ok(pending) => {
                for request in pending.requests {
                    self.push(Push::Credential(request));
                }
            }
            Err(Failure::Rejected { code: -32601, .. }) => {}
            Err(error) => return Err(error),
        }
        Ok(())
    }

    async fn resume(&mut self, id: &str) -> Result<SessionOpen> {
        self.rpc
            .call("session.resume", json!({"session_id": id}))
            .await
    }

    async fn load_cron(&mut self) -> Result<()> {
        match self.rpc.call::<CronList>("cron.list", json!({})).await {
            Ok(reply) => {
                (self.notify)(Update::Cron(reply.jobs));
            }
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::ActionError {
                    key: "gui.op.load_failed",
                    detail: error.message(),
                });
            }
            Err(error) => return Err(error),
        }
        Ok(())
    }

    /// Write the hosted backend's key, probe it and point the running loop at
    /// the cloud backend, the way the web client's key panel does.
    async fn save_memory_cloud_key(&mut self, key: String) -> Result<()> {
        match self
            .rpc
            .call::<SettingsSet>(
                "settings.set",
                json!({
                    "key": "plugins.config.everos-cloud-memory.api_key",
                    "value": key.as_str(),
                }),
            )
            .await
        {
            Ok(reply) if reply.applied => {}
            Ok(reply) => {
                (self.notify)(Update::MemoryCloudKeyFailed {
                    rejected: false,
                    detail: reply
                        .warning
                        .unwrap_or_else(|| "The gateway did not apply the cloud key.".into()),
                });
                return Ok(());
            }
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::MemoryCloudKeyFailed {
                    rejected: false,
                    detail: error.message(),
                });
                return Ok(());
            }
            Err(error) => return Err(error),
        }
        let probe = match self
            .rpc
            .call::<MemoryCloudProbe>("settings.everosCloud", json!({}))
            .await
        {
            Ok(probe) => probe,
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::MemoryCloudKeyFailed {
                    rejected: false,
                    detail: error.message(),
                });
                return Ok(());
            }
            Err(error) => return Err(error),
        };
        if probe.status.as_deref() != Some("ok") {
            (self.notify)(Update::MemoryCloudKeyFailed {
                rejected: true,
                detail: probe
                    .hint
                    .unwrap_or_else(|| "That key was rejected. Check it and try again.".into()),
            });
            return Ok(());
        }
        let applied = match self
            .rpc
            .call::<MemoryApplyRuntime>("memory.applyRuntime", json!({}))
            .await
        {
            Ok(applied) => applied,
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::MemoryCloudKeyAccepted {
                    notice: Some(error.message()),
                });
                return Ok(());
            }
            Err(error) => return Err(error),
        };
        let queued = applied.state.as_deref() == Some("queued");
        let notice = if applied.ok && !queued {
            None
        } else {
            Some(
                applied
                    .detail
                    .unwrap_or_else(|| "Saved. It applies at the next start.".into()),
            )
        };
        (self.notify)(Update::MemoryCloudKeyAccepted { notice });
        Ok(())
    }

    /// Write the memory page's backend through settings; the page reads the
    /// store again when the update lands.
    async fn set_memory_backend(&mut self, backend: String) -> Result<()> {
        (self.notify)(Update::MemorySwitchStarted {
            backend: backend.clone(),
        });
        match self
            .rpc
            .call::<SettingsSet>(
                "settings.set",
                json!({"key": "memory.backend", "value": backend.as_str()}),
            )
            .await
        {
            Ok(reply) if reply.applied => {
                (self.notify)(Update::MemorySwitched {
                    backend,
                    warning: reply.warning,
                });
            }
            Ok(reply) => {
                (self.notify)(Update::MemorySwitchFailed(reply.warning.unwrap_or_else(
                    || "The gateway did not apply the memory backend.".into(),
                )));
            }
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::MemorySwitchFailed(error.message()));
            }
            Err(error) => return Err(error),
        }
        Ok(())
    }

    /// The registered machines, with the state of each one's link and node.
    async fn load_machines(&mut self, refresh: bool, id: Option<String>) -> Result<()> {
        let mut params = json!({"refresh": refresh});
        if let Some(id) = id {
            params["id"] = json!(id);
        }
        match self.rpc.call::<MachineRows>("machines.list", params).await {
            Ok(reply) => (self.notify)(Update::Machines(reply.rows)),
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::MachinesFailed(error.message()));
            }
            Err(error) => return Err(error),
        }
        Ok(())
    }

    /// The private keys on this computer, as the register form proposes them.
    /// A read that fails proposes none: the owner can still type a path.
    async fn load_local_keys(&mut self) -> Result<()> {
        let keys = match self
            .rpc
            .call::<MachinesLocalKeysReply>("machines.local_keys", json!({}))
            .await
        {
            Ok(reply) => reply.keys,
            Err(Failure::Rejected { .. }) => Vec::new(),
            Err(error) => return Err(error),
        };
        (self.notify)(Update::LocalKeys(keys));
        Ok(())
    }

    async fn load_ext_agents(&mut self, probe: bool) -> Result<()> {
        self.read_agents(probe, false).await
    }

    async fn read_agents(&mut self, probe: bool, rescan: bool) -> Result<()> {
        let mut params = json!({"probe":probe});
        if rescan {
            params["refresh_login_env"] = json!(true);
        }
        let reply: ExtAgentRows = self.rpc.call_within("subagents.list", params, 60).await?;
        (self.notify)(Update::ExtAgents {
            rows: reply.rows,
            probed: probe,
        });
        Ok(())
    }

    async fn toggle_agent(&mut self, name: String, enabled: bool) -> Result<()> {
        let params = json!({"name": name, "enabled": enabled});
        match self
            .rpc
            .call_within::<AgentWrite>("subagents.toggle", params, 180)
            .await
        {
            Ok(reply) => (self.notify)(Update::AgentToggled {
                name,
                ok: true,
                enabled: reply.enabled.unwrap_or(enabled),
                detail: String::new(),
                remedy: None,
            }),
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::AgentToggled {
                    name,
                    ok: false,
                    enabled,
                    detail: error.message(),
                    remedy: error.remedy().cloned(),
                });
            }
            Err(error) => return Err(error),
        }
        self.load_ext_agents(enabled).await
    }

    async fn update_agent(
        &mut self,
        name: String,
        params: Value,
        probe: bool,
        connect: bool,
    ) -> Result<()> {
        let description = params
            .get("description")
            .and_then(Value::as_str)
            .map(str::to_owned);
        let (ok, detail, remedy) = match self
            .rpc
            .call_within::<AgentWrite>("subagents.update", params, 180)
            .await
        {
            Ok(_) => (true, String::new(), None),
            Err(error @ Failure::Rejected { .. }) => {
                (false, error.message(), error.remedy().cloned())
            }
            Err(error) => return Err(error),
        };
        if ok && connect {
            self.toggle_agent(name, true).await?;
            return Ok(());
        }
        (self.notify)(Update::AgentSaved {
            name,
            description,
            ok,
            detail,
            remedy,
        });
        self.load_ext_agents(probe && ok).await
    }

    async fn migrate_agent(&mut self, upgrade: crate::app::AgentUpgrade) -> Result<()> {
        let name = upgrade.name.clone();
        // Recheck the disabled entry before the two separate writes. Another
        // client may have replaced it while the confirmation was open.
        let rows: ExtAgentRows = self
            .rpc
            .call("subagents.list", json!({"probe":false}))
            .await?;
        if !rows
            .rows
            .iter()
            .any(|row| crate::app::AgentUpgrade::from_row(row).as_ref() == Some(&upgrade))
        {
            (self.notify)(Update::AgentConnected {
                name,
                ok: false,
                detail: crate::i18n::tr(
                    "The agent changed. Review the current entry before upgrading.",
                ),
                remedy: None,
            });
            (self.notify)(Update::ExtAgents {
                rows: rows.rows,
                probed: false,
            });
            return Ok(());
        }
        // Removal is its own RPC and leaves no snapshot; list rows omit secrets
        // and custom fields, so a failed add cannot be rolled back from here.
        let removed = agent_result(
            self.rpc
                .call_within::<AgentWrite>("subagents.remove", json!({"name":name}), 60)
                .await,
        )?;
        let result = match removed {
            Ok(reply) if reply.removed == Some(true) => {
                let mut params = json!({"name":name,"preset":upgrade.preset});
                if !upgrade.description.is_empty() {
                    params["description"] = json!(upgrade.description);
                }
                if let Some(machine) = upgrade.machine {
                    params["machine"] = json!(machine);
                }
                agent_result(
                    self.rpc
                        .call_within::<AgentWrite>("subagents.add", params, 180)
                        .await,
                )?
                .and_then(|reply| {
                    if reply.added {
                        Ok(())
                    } else {
                        Err(crate::i18n::localize("The preset was not added.".into()))
                    }
                })
                .map_err(|detail| {
                    crate::i18n::fill(
                        "The old connection was removed. Reconnect the preset to retry. {detail}",
                        &[("detail", &detail)],
                    )
                })
            }
            Ok(_) => Err(crate::i18n::localize(
                "The old connection was not removed.".into(),
            )),
            Err(detail) => Err(detail),
        };
        (self.notify)(Update::AgentConnected {
            name,
            ok: result.is_ok(),
            detail: result.err().unwrap_or_default(),
            remedy: None,
        });
        self.load_ext_agents(true).await
    }

    async fn wait_machine_connect<T: DeserializeOwned>(
        &mut self,
        method: &'static str,
        params: Value,
        cancel_name: &str,
        mut cancel: oneshot::Receiver<()>,
        generation: u64,
        ceiling_ms: u64,
        grace_ms: u64,
    ) -> Result<ConnectWait<T>> {
        let id = match self.rpc.send_request(method, params).await {
            Ok(id) => id,
            Err(error) => return Ok(ConnectWait::Answered(Err(error))),
        };
        let deadline = crate::clock::now_ms().saturating_add(ceiling_ms);
        enum First {
            Reply(Result<(usize, Result<Value>)>),
            Stop(MachineConnectStopped),
        }
        let first_targets = [(id, method)];
        let first = {
            let receive = self.rpc.wait_reply_any(&first_targets);
            tokio::pin!(receive);
            let cancel_wait = async {
                match (&mut cancel).await {
                    Ok(()) => {}
                    Err(_) => std::future::pending::<()>().await,
                }
            };
            tokio::pin!(cancel_wait);
            let timer = delay_ms(ceiling_ms);
            tokio::pin!(timer);
            tokio::select! {
                reply = &mut receive => First::Reply(reply),
                _ = &mut cancel_wait => First::Stop(MachineConnectStopped::Cancelled),
                _ = &mut timer => First::Stop(MachineConnectStopped::Timeout),
            }
        };
        let reason = match first {
            First::Reply(Ok((_, Ok(value)))) => {
                let parsed = serde_json::from_value(value)
                    .map_err(|_| Failure::Protocol("The gateway returned an invalid RPC result."));
                return Ok(ConnectWait::Answered(parsed));
            }
            First::Reply(Ok((_, Err(error)))) => {
                return Ok(ConnectWait::Answered(Err(error)));
            }
            First::Reply(Err(error)) => return Err(error),
            First::Stop(reason) => reason,
        };
        let stop_id = self
            .rpc
            .send_request("subagents.test_cancel", json!({"name": cancel_name}))
            .await
            .ok();
        let grace_end = crate::clock::now_ms().saturating_add(grace_ms);
        let mut wait_end = grace_end;
        let mut answer: Option<StopAnswer> = None;
        let mut late = false;
        loop {
            let remaining = wait_end.saturating_sub(crate::clock::now_ms());
            let mut targets = vec![(id, method)];
            if answer.is_none()
                && let Some(stop_id) = stop_id
            {
                targets.push((stop_id, "subagents.test_cancel"));
            }
            enum Next {
                Reply(Result<(usize, Result<Value>)>),
                Timer,
            }
            let next = {
                let receive = self.rpc.wait_reply_any(&targets);
                tokio::pin!(receive);
                let timer = delay_ms(remaining);
                tokio::pin!(timer);
                tokio::select! {
                    reply = &mut receive => Next::Reply(reply),
                    _ = &mut timer => Next::Timer,
                }
            };
            match next {
                Next::Reply(Err(error)) => return Err(error),
                Next::Reply(Ok((0, Ok(value)))) => {
                    let parsed = serde_json::from_value(value).map_err(|_| {
                        Failure::Protocol("The gateway returned an invalid RPC result.")
                    });
                    return Ok(ConnectWait::Answered(parsed));
                }
                Next::Reply(Ok((0, Err(error)))) => {
                    return Ok(ConnectWait::Answered(Err(error)));
                }
                Next::Reply(Ok((1, reply))) => {
                    let said = match reply {
                        Ok(value)
                            if value
                                .get("cancelled")
                                .and_then(Value::as_bool)
                                .unwrap_or(false) =>
                        {
                            StopAnswer::Stopped
                        }
                        Ok(_) => StopAnswer::Nothing,
                        Err(_) => StopAnswer::Unknown,
                    };
                    answer = Some(said);
                    if said == StopAnswer::Nothing && !late {
                        late = true;
                        let now = crate::clock::now_ms();
                        let rest = deadline.saturating_sub(now).max(grace_ms);
                        wait_end = now.saturating_add(rest);
                        (self.notify)(Update::MachineConnectLate { generation });
                    }
                }
                Next::Reply(Ok(_)) => {}
                Next::Timer => {
                    if late {
                        return Ok(ConnectWait::Stopped {
                            stopped: MachineConnectStopped::Missed,
                            late_id: id,
                        });
                    }
                    let stopped = match reason {
                        MachineConnectStopped::Cancelled => {
                            if answer == Some(StopAnswer::Stopped) {
                                MachineConnectStopped::Cancelled
                            } else {
                                MachineConnectStopped::Unconfirmed
                            }
                        }
                        other => other,
                    };
                    return Ok(ConnectWait::Stopped {
                        stopped,
                        late_id: id,
                    });
                }
            }
        }
    }

    async fn drain_late_connect(&mut self) -> Result<()> {
        let Some((meta, reply)) = self.rpc.take_late_reply() else {
            return Ok(());
        };
        if reply.get("error").is_some() {
            let data = &reply["error"]["data"];
            let detail = data
                .get("detail")
                .and_then(Value::as_str)
                .filter(|text| !text.trim().is_empty())
                .map(str::to_owned)
                .unwrap_or_else(|| {
                    reply["error"]["message"]
                        .as_str()
                        .map(str::to_owned)
                        .unwrap_or_else(|| shared_or("gui.agent.bad_save", "Change not saved"))
                });
            let cancelled = data
                .get("cancelled")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            (self.notify)(Update::PresetConnected {
                generation: meta.generation,
                kind: meta.kind,
                name: meta.name,
                ok: false,
                detail,
                cancelled,
                late: true,
            });
            return Ok(());
        }
        let name = if meta.method == "subagents.add" {
            serde_json::from_value::<AgentWrite>(reply["result"].clone())
                .ok()
                .map(|reply| reply.name)
                .filter(|name| !name.is_empty())
                .unwrap_or_else(|| meta.name.clone())
        } else {
            meta.name.clone()
        };
        (self.notify)(Update::PresetConnected {
            generation: meta.generation,
            kind: meta.kind,
            name,
            ok: true,
            detail: String::new(),
            cancelled: false,
            late: true,
        });
        match meta.kind {
            MachineConnectKind::Connect => {
                self.load_ext_agents(false).await?;
                self.load_subagent_presets().await?;
            }
            MachineConnectKind::Reconnect => {
                self.load_subagent_presets().await?;
                self.load_ext_agents(true).await?;
            }
        }
        Ok(())
    }

    /// The presets a machine's node can start, and where each of them
    /// already runs. The list is a catalogue, not the roster: a preset is
    /// here whether or not an entry holds it.
    async fn load_subagent_presets(&mut self) -> Result<()> {
        match self
            .rpc
            .call::<SubagentPresetsReply>("subagents.presets", json!({}))
            .await
        {
            Ok(reply) => (self.notify)(Update::SubagentPresets(reply.presets)),
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::SubagentPresetsFailed(error.message()));
            }
            Err(error) => return Err(error),
        }
        Ok(())
    }

    async fn interrupt(&mut self, session_key: &str, id: &str) -> Result<bool> {
        let reply: SubagentStopReply = self
            .rpc
            .call(
                "subagent.interrupt",
                json!({"subagent_id": id, "session_key": session_key}),
            )
            .await?;
        Ok(reply.found)
    }

    async fn load_dag_runs(&mut self) -> Result<()> {
        let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
            (self.notify)(Update::DagRuns {
                session: String::new(),
                runs: Vec::new(),
            });
            return Ok(());
        };
        let reply: DagRunList = self
            .rpc
            .call(
                "tasks.list",
                json!({"session_key": session.clone(), "kind": "dag"}),
            )
            .await?;
        let runs = reply
            .tasks
            .into_iter()
            .filter(|row| row.kind == "dag")
            .collect();
        (self.notify)(Update::DagRuns { session, runs });
        Ok(())
    }

    async fn load_dag(&mut self, run_id: String) -> Result<()> {
        let session = self
            .current
            .as_ref()
            .map(|entry| entry.id.clone())
            .unwrap_or_default();
        let mut params = json!({"run_id": run_id.clone()});
        if !session.is_empty() {
            params["session_key"] = json!(session.clone());
        }
        match self.rpc.call::<DagGet>("dag.get", params).await {
            Ok(reply) => {
                (self.notify)(Update::DagSnapshot {
                    session,
                    snapshot: Box::new(reply.run),
                });
            }
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::DagSnapshotFailed {
                    session,
                    run_id,
                    message: error.message(),
                });
            }
            Err(error) => return Err(error),
        }
        Ok(())
    }

    async fn index_pending_documents(&mut self, base_id: &str) -> Result<()> {
        let docs: KnowledgeDocuments = self
            .rpc
            .call("knowledge.documents.list", json!({"base_id": base_id}))
            .await?;
        for doc in docs
            .documents
            .into_iter()
            .filter(|doc| doc.status == "pending")
        {
            let result = self
                .rpc
                .call_within::<Value>(
                    "knowledge.documents.index",
                    json!({"document_id":doc.id}),
                    180,
                )
                .await;
            match result {
                Ok(_) => {}
                Err(error @ Failure::Rejected { .. }) => {
                    (self.notify)(Update::KnowledgeDocumentFailed(error.message()))
                }
                Err(error) => return Err(error),
            }
        }
        Ok(())
    }

    async fn index_added_document(
        &mut self,
        base_id: &str,
        folder_id: &str,
        mut added: KnowledgeDocumentReply,
    ) -> Result<()> {
        if !folder_id.is_empty() {
            added = self
                .rpc
                .call(
                    "knowledge.documents.move",
                    json!({"document_id":added.document.id,"folder_id":folder_id}),
                )
                .await?;
        }
        let id = added.document.id.clone();
        (self.notify)(Update::KnowledgeIndexing(base_id.into(), added.document));
        self.reload_knowledge_folders(base_id).await;
        self.index_document(base_id, &id).await
    }

    async fn index_document(&mut self, base_id: &str, id: &str) -> Result<()> {
        let result = self
            .rpc
            .call_within::<Value>("knowledge.documents.index", json!({"document_id":id}), 180)
            .await;
        if let Err(error) = result {
            if matches!(error, Failure::Rejected { .. }) {
                self.reload_knowledge_docs(base_id).await?;
            }
            return Err(error);
        }
        self.reload_knowledge(base_id).await?;
        (self.notify)(Update::KnowledgeRebuilt(id.into()));
        Ok(())
    }

    async fn reload_knowledge_docs(&mut self, base_id: &str) -> Result<()> {
        let docs: KnowledgeDocuments = self
            .rpc
            .call("knowledge.documents.list", json!({"base_id": base_id}))
            .await?;
        (self.notify)(Update::KnowledgeDocs(base_id.to_owned(), docs.documents));
        Ok(())
    }

    async fn reload_knowledge_folders(&mut self, base_id: &str) {
        let folders = self
            .rpc
            .call::<KnowledgeFolders>("knowledge.folders.list", json!({"base_id": base_id}))
            .await
            .map(|reply| reply.folders)
            .unwrap_or_default();
        (self.notify)(Update::KnowledgeFolders(base_id.to_owned(), folders));
    }

    async fn knowledge_chunks(
        &mut self,
        document_id: String,
        epoch: u64,
        op: crate::app::knowledge::ChunkOp,
    ) -> Result<()> {
        use crate::app::knowledge::{ChunkOp, PAGE_SIZE};
        let (method, params) = match op {
            ChunkOp::Read {
                page,
                query,
                available,
            } => {
                let mut params =
                    json!({"document_id":document_id,"page":page,"page_size":PAGE_SIZE});
                // Search returns the top matches, independent of offset and availability.
                if !query.is_empty() {
                    params["query"] = json!(query);
                } else if let Some(available) = available {
                    params["available"] = json!(available);
                }
                let reply: KnowledgeChunksReply =
                    self.rpc.call("knowledge.documents.chunks", params).await?;
                (self.notify)(Update::KnowledgeChunks {
                    document_id,
                    epoch,
                    chunks: reply.chunks,
                    total: reply.total,
                });
                return Ok(());
            }
            ChunkOp::Switch { ids, enabled } => (
                "knowledge.chunks.switch",
                json!({"document_id":document_id, "chunk_ids":ids, "enabled":enabled}),
            ),
            ChunkOp::Delete(ids) => (
                "knowledge.chunks.delete",
                json!({"document_id":document_id, "chunk_ids":ids}),
            ),
            ChunkOp::Create(text) => (
                "knowledge.chunks.create",
                json!({"document_id":document_id, "text":text}),
            ),
            ChunkOp::Edit { chunk_id, text } => (
                "knowledge.chunks.update",
                json!({"document_id":document_id, "chunk_id":chunk_id, "text":text}),
            ),
        };
        let reply: Value = self.rpc.call(method, params).await?;
        let count = reply["remaining"]
            .as_u64()
            .or_else(|| reply["chunk"]["total_chunks"].as_u64().filter(|n| *n > 0));
        (self.notify)(Update::ChunksChanged {
            document_id,
            epoch,
            count,
        });
        Ok(())
    }

    async fn reload_knowledge(&mut self, base_id: &str) -> Result<()> {
        self.reload_knowledge_docs(base_id).await?;
        let bases: KnowledgeBases = self.rpc.call("knowledge.bases.list", json!({})).await?;
        (self.notify)(Update::KnowledgeBases(bases.bases));
        self.reload_knowledge_folders(base_id).await;
        Ok(())
    }

    async fn load_export_turns(&mut self, session_key: String) -> Result<()> {
        match self
            .rpc
            .call::<TrajectoryTurns>("trajectory.turns", json!({"session_key": session_key}))
            .await
        {
            Ok(reply) => {
                (self.notify)(Update::ExportTurns {
                    title: reply.title,
                    turns: reply.turns,
                });
            }
            Err(error) => (self.notify)(Update::ExportTurnsFailed(error.message())),
        }
        Ok(())
    }

    async fn refresh_report(&mut self, report_id: String) -> Result<()> {
        match self
            .rpc
            .call::<BugReportStatus>("bugreport.status", json!({"report_id": report_id}))
            .await
        {
            Ok(status) => (self.notify)(Update::ReportStatus(Box::new(status))),
            Err(error) if error.code() == Some(-32024) => (self.notify)(Update::ReportGone),
            Err(error) => (self.notify)(Update::ReportLost(error.message())),
        }
        Ok(())
    }

    async fn report_act_error(&mut self, report_id: String, failure: Failure) -> Result<()> {
        if failure.code() == Some(-32024) {
            (self.notify)(Update::ReportGone);
            return Ok(());
        }
        if failure.code() == Some(-32027) {
            (self.notify)(Update::ReportConflict(id_list(&failure)));
            return Ok(());
        }
        if let Some(reason) = report_state_reason(&failure) {
            match reason.as_str() {
                "not_acknowledged" | "undecided" | "risk_not_accepted" => {
                    (self.notify)(Update::ReportStateRefused {
                        reason,
                        item_ids: id_list(&failure),
                    });
                    return Ok(());
                }
                "wrong_phase" | "not_retryable" => {
                    self.refresh_report(report_id).await?;
                    return Ok(());
                }
                _ => {}
            }
        }
        if !failure.answered() {
            self.refresh_report(report_id).await?;
            return Ok(());
        }
        (self.notify)(Update::ReportFault(failure.message()));
        Ok(())
    }

    fn board_reply(&self, session_key: String, reply: Value) {
        match parse_board_reply(reply) {
            Some(BoardReply::Snapshot(board)) => {
                (self.notify)(Update::TaskBoard { session_key, board })
            }
            Some(BoardReply::Delta(delta)) if delta.session_key == session_key => {
                (self.notify)(Update::TaskBoardDelta(delta))
            }
            _ => (self.notify)(Update::TaskBoardReadFailed(session_key)),
        }
    }

    async fn load_boards(&mut self) -> Result<()> {
        let reply: TaskBoards = self
            .rpc
            .call(
                "tasks.boards",
                json!({"include_completed": self.include_completed}),
            )
            .await?;
        (self.notify)(Update::Boards(reply));
        Ok(())
    }

    async fn finish_task_stop(
        &mut self,
        session: String,
        key: String,
        epoch: u64,
        result: Result<bool>,
    ) -> Result<()> {
        match result {
            Ok(found) => {
                (self.notify)(Update::TaskStopped {
                    session,
                    key,
                    found,
                });
                self.load_tasks(epoch).await
            }
            Err(e @ Failure::Rejected { .. }) => {
                (self.notify)(Update::TaskStopFailed {
                    session,
                    key,
                    message: e.message(),
                });
                Ok(())
            }
            Err(e) => Err(e),
        }
    }

    async fn load_tasks(&mut self, epoch: u64) -> Result<()> {
        let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
            (self.notify)(Update::Tasks {
                session: String::new(),
                rows: Vec::new(),
                epoch,
            });
            return Ok(());
        };
        let reply: TaskList = self
            .rpc
            .call("tasks.list", json!({"session_key": session}))
            .await?;
        (self.notify)(Update::Tasks {
            session,
            rows: reply.tasks,
            epoch,
        });
        Ok(())
    }

    async fn load_roster(&mut self) -> Result<()> {
        let reply: ExtAgentRows = self
            .rpc
            .call("subagents.list", json!({"probe": false}))
            .await?;
        (self.notify)(Update::Roster(reply.rows));
        Ok(())
    }

    /// The Agent Plugin packages the host can see.
    async fn load_packages(&mut self) -> Result<()> {
        let reply: AgentPluginList = self.rpc.call("agent_plugins.list", json!({})).await?;
        (self.notify)(Update::Packages {
            packages: reply.packages,
            problems: reply.problems,
        });
        Ok(())
    }

    /// The extension surface: the tools the loop offers and the MCP servers it
    /// talks to, with the tools the reader switched off read from the config.
    async fn load_ext(&mut self) -> Result<()> {
        let ext: ExtList = self.rpc.call("ext.list", json!({})).await?;
        let (disabled, skill_hub_on, project_skills_on, picture_search, config_path) = match self
            .rpc
            .call::<SettingsGet>("settings.get", json!({}))
            .await
        {
            Ok(reply) => (
                disabled_tools(&reply.settings),
                reply.skill_hub_on,
                reply.project_skills_on,
                reply.picture_search,
                reply.config_path,
            ),
            Err(_) => (Vec::new(), false, true, None, String::new()),
        };
        (self.notify)(Update::Ext {
            tools: ext.tools,
            mcp: ext.mcp,
            disabled_tools: disabled,
            skills: ext.skills,
            skill_hub_on,
            project_skills_on,
            picture_search,
            config_path,
        });
        Ok(())
    }

    async fn load_project_skills(&mut self, dir: &str) -> Result<()> {
        match self
            .rpc
            .call::<ProjectSkillsReply>(
                "skills.manage",
                json!({"action": "project_list", "project_dir": dir}),
            )
            .await
        {
            Ok(reply) => (self.notify)(Update::ProjectSkills(Box::new(reply))),
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::ProjectSkillsFailed(error.message()));
            }
            Err(error) => return Err(error),
        }
        Ok(())
    }

    async fn installed_skill_name(
        &mut self,
        scope: &str,
        project_dir: Option<&str>,
        id: &str,
        skill_id: &str,
    ) -> Result<Option<String>> {
        let matches = |row: &crate::protocol::ExtSkill| {
            row.hub && !row.hub_id.is_empty() && (row.hub_id == id || row.hub_id == skill_id)
        };
        if scope == "project" {
            let Some(dir) = project_dir.filter(|dir| !dir.is_empty()) else {
                return Ok(None);
            };
            match self
                .rpc
                .call::<ProjectSkillsReply>(
                    "skills.manage",
                    json!({"action": "project_list", "project_dir": dir}),
                )
                .await
            {
                Ok(reply) => Ok(reply
                    .project_skills
                    .iter()
                    .find(|row| matches(row))
                    .map(|row| row.name.clone())),
                Err(Failure::Rejected { .. }) => Ok(None),
                Err(error) => Err(error),
            }
        } else {
            match self.rpc.call::<ExtList>("ext.list", json!({})).await {
                Ok(reply) => Ok(reply
                    .skills
                    .iter()
                    .find(|row| matches(row))
                    .map(|row| row.name.clone())),
                Err(Failure::Rejected { .. }) => Ok(None),
                Err(error) => Err(error),
            }
        }
    }

    async fn load_browser(&mut self) -> Result<()> {
        let state: BrowserState = self.rpc.call("browser.state", json!({})).await?;
        let started = state.started.unwrap_or(false);
        let headful = state.headful.unwrap_or(false);
        let mut tabs = None;
        let mut frame = None;
        if !started {
            self.rpc.favicons.clear();
        } else {
            let tab_reply: BrowserTabsReply = self
                .rpc
                .call("browser.tabs", json!({"action": "list"}))
                .await?;
            tabs = tab_reply.tabs;
            if !headful {
                let frame_reply: BrowserFrameReply = self
                    .rpc
                    .call("browser.frame", json!({"quality": 60}))
                    .await?;
                frame = frame_reply.jpeg.as_deref().and_then(decode_browser_jpeg);
                self.rpc
                    .request_favicons(tabs.as_deref().unwrap_or_default())
                    .await?;
            }
        }
        (self.notify)(Update::Browser { state, tabs, frame });
        Ok(())
    }

    fn browser_failed(&self, state: BrowserState) {
        (self.notify)(Update::Browser {
            state,
            tabs: None,
            frame: None,
        });
    }

    async fn load_settings_info(&mut self) -> Result<()> {
        let reply: SettingsGet = self.rpc.call("settings.get", json!({})).await?;
        let stated = reply
            .settings
            .get("agents")
            .and_then(|value| value.get("defaults"))
            .and_then(|value| value.get("workspace"))
            .and_then(|value| value.as_str())
            .filter(|value| !value.trim().is_empty())
            .map(str::to_owned);
        let workspace = stated.unwrap_or_else(|| {
            let dir = reply
                .config_path
                .rsplit_once(['/', '\\'])
                .map(|(dir, _)| dir)
                .unwrap_or("");
            if dir.is_empty() {
                "~/.raven/workspace".into()
            } else {
                format!("{dir}/workspace")
            }
        });
        (self.notify)(Update::AboutSettings {
            config_path: reply.config_path,
            workspace,
            settings: reply.settings,
            context_window_tokens: reply.context_window_tokens,
        });
        Ok(())
    }

    async fn load_roles(&mut self) -> Result<()> {
        let everos: EverosRoles = match self.rpc.call("settings.everos", json!({})).await {
            Ok(roles) => roles,
            Err(Failure::Rejected { .. }) => EverosRoles {
                available: true,
                owned: true,
                ..Default::default()
            },
            Err(error) => return Err(error),
        };
        self.load_settings_info().await?;
        self.load_models().await?;
        (self.notify)(Update::Roles(everos));
        Ok(())
    }

    async fn load_channels(&mut self) -> Result<()> {
        let reply: ChannelsStatus = self.rpc.call("channels.status", json!({})).await?;
        (self.notify)(Update::Channels {
            rows: reply.channels,
            gateway_running: reply.gateway_running,
        });
        Ok(())
    }

    /// The sign-in code for one channel, read off the live adapter. The code
    /// is a picture, so it is drawn here and the panel only shows pixels.
    async fn load_channel_qr(&mut self, name: String) -> Result<()> {
        let reply: ChannelsQrReply = self
            .rpc
            .call("channels.qr", json!({ "name": name }))
            .await?;
        let image = reply
            .qr
            .as_deref()
            .and_then(decode_data_url_image)
            .map(|(width, height, rgba)| Pixels::from_rgba(width, height, rgba));
        let phase = if reply.connected {
            ChannelQrPhase::Done
        } else if !reply.running {
            ChannelQrPhase::Down
        } else if image.is_some() {
            ChannelQrPhase::Scan
        } else if reply.qr_text.is_some() {
            ChannelQrPhase::NoCode
        } else {
            ChannelQrPhase::Waiting
        };
        (self.notify)(Update::ChannelQr {
            name,
            phase,
            image,
            text: reply.qr_text,
        });
        Ok(())
    }

    async fn load_import_status(&mut self) -> Result<()> {
        let status: ImportStatus = self.rpc.call("import.status", json!({})).await?;
        (self.notify)(Update::ImportStatus { status });
        Ok(())
    }

    async fn load_archive(&mut self) -> Result<()> {
        let reply: SessionList = self
            .rpc
            .call(
                "session.list",
                json!({"archived": true, "channels": ["tui", "cron"]}),
            )
            .await?;
        (self.notify)(Update::Archive(reply.sessions));
        Ok(())
    }

    async fn load_models(&mut self) -> Result<()> {
        self.read_models(Update::ModelLoadFailed).await
    }

    async fn read_models(&mut self, failure: Update) -> Result<()> {
        let current = self.current.as_ref().map(|session| session.id.clone());
        let params = match current {
            Some(id) => json!({"session_id": id}),
            None => json!({}),
        };
        match self.rpc.call::<ModelOptions>("model.options", params).await {
            Ok(options) => {
                (self.notify)(Update::Models(options));
                Ok(())
            }
            Err(Failure::Rejected { .. }) => {
                (self.notify)(failure);
                Ok(())
            }
            Err(error) => Err(error),
        }
    }

    async fn load_session_options(&mut self, model: Option<String>) -> Result<()> {
        let session = self.current.as_ref().map(|entry| entry.id.clone());
        let mode_params = match &session {
            Some(id) => json!({"session_key": id}),
            None => json!({}),
        };
        match self
            .rpc
            .call::<SessionModeReply>("session.set_mode", mode_params)
            .await
        {
            Ok(reply) => (self.notify)(Update::Tier {
                mode: reply.mode,
                options: reply.available_modes,
            }),
            Err(Failure::Rejected { .. }) => (self.notify)(Update::Tier {
                mode: None,
                options: Vec::new(),
            }),
            Err(error) => return Err(error),
        }
        let mut effort_params = match &session {
            Some(id) => json!({"session_key": id}),
            None => json!({"session_key": ""}),
        };
        if session.is_none()
            && let Some(model) = model.filter(|model| !model.trim().is_empty())
        {
            effort_params["model"] = json!(model);
        }
        match self
            .rpc
            .call::<SessionEffortReply>("session.set_effort", effort_params)
            .await
        {
            Ok(reply) => (self.notify)(Update::Effort {
                effort: reply.effort,
                default_effort: reply.default_effort,
                options: reply.options,
            }),
            Err(Failure::Rejected { .. }) => (self.notify)(Update::Effort {
                effort: None,
                default_effort: None,
                options: Vec::new(),
            }),
            Err(error) => return Err(error),
        }
        Ok(())
    }

    async fn park_current(&mut self) -> Result<()> {
        if let Some(session) = self.current.take()
            && let Some(subscription) = self.subscription.take()
        {
            self.rpc.background.push_back((session.id, subscription));
        }
        while self.rpc.background.len() > BACKGROUND_LIMIT {
            if let Some((key, subscription)) = self.rpc.background.pop_front() {
                (self.notify)(Update::Evicted(key));
                self.unsubscribe(subscription).await?;
            }
        }
        Ok(())
    }

    /// Open a conversation by its id, saying a failure as the toast the web
    /// client raises rather than as a turn error.
    async fn open_session(&mut self, session: Session) -> Result<()> {
        let view = match self.resume(&session.id).await {
            Ok(view) => view,
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::OpenFailed(error.message()));
                return Ok(());
            }
            Err(error) => return Err(error),
        };
        match self.open(session, view, false).await {
            Ok(()) => Ok(()),
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::OpenFailed(error.message()));
                Ok(())
            }
            Err(error) => Err(error),
        }
    }

    /// Run one plugin, skill or tool write. A refusal is toasted with the
    /// shared operation-failed copy, the way the web client words every
    /// settings-page write, and comes back as None; a lost connection still
    /// ends the worker.
    async fn plugin_call<T: DeserializeOwned>(
        &mut self,
        method: &'static str,
        params: Value,
    ) -> Result<Option<T>> {
        match self.rpc.call::<T>(method, params).await {
            Ok(reply) => Ok(Some(reply)),
            Err(error @ Failure::Rejected { .. }) => {
                (self.notify)(Update::OperationFailed(error.message()));
                Ok(None)
            }
            Err(error) => Err(error),
        }
    }

    fn push_binary_frame(&self, frame: BrowserFramePacket) {
        (self.notify)(Update::BrowserFrame {
            url: frame.url,
            title: frame.title,
            loading: frame.loading,
            frame: decode_image_bytes(&frame.jpeg),
        });
    }

    fn push(&self, push: Push) {
        let session = self.current.as_ref().map(|s| s.id.as_str());
        if let Some(update) = route_push(
            push,
            session,
            self.subscription.as_deref(),
            &self.rpc.background,
        ) {
            (self.notify)(update);
        }
    }

    fn flush(&mut self) {
        for push in std::mem::take(&mut self.rpc.buffered) {
            self.push(push);
        }
        for frame in std::mem::take(&mut self.rpc.buffered_frames) {
            self.push_binary_frame(frame);
        }
    }

    async fn watch_upgrade(&mut self, since_ms: u64) -> Result<()> {
        let mut watch = UpgradeWatch::new(since_ms);
        let mut wait = UpgradeWatch::FIRST_DELAY_MS;
        loop {
            delay_ms(wait).await;
            let now = crate::clock::now_ms();
            let status = self.rpc.upgrade_status().await;
            let root = if status.is_none() {
                Some(self.rpc.probe_root().await)
            } else {
                None
            };
            match watch.tick(now, status, root) {
                WatchStep::Wait(ms) => wait = ms,
                WatchStep::Measure {
                    text,
                    progress,
                    moved,
                    wait: ms,
                } => {
                    (self.notify)(Update::UpgradeProgress {
                        text,
                        progress,
                        moved,
                    });
                    wait = ms;
                }
                WatchStep::Done => {
                    (self.notify)(Update::UpgradeDone);
                    return Err(Failure::Connection("The upgrade restarted the gateway."));
                }
                WatchStep::Failed { text, detail } => {
                    (self.notify)(Update::UpgradeStopped { text, detail });
                    return Ok(());
                }
            }
        }
    }

    async fn act(&mut self, action: Action) -> Result<()> {
        // Replay and write acknowledgements must reach the view before their
        // buffered events. Long unrelated calls must not stall a live turn.
        if !matches!(
            action,
            Action::Open(_)
                | Action::ResumeCached(_)
                | Action::ArchiveSession { .. }
                | Action::New { .. }
                | Action::EnterDraft
                | Action::Delete { .. }
                | Action::Send { .. }
                | Action::SlashClear { .. }
                | Action::LoadTaskBoard { .. }
                | Action::LoadExt
        ) {
            self.rpc.live = Some(LiveRoute {
                session: self.current.as_ref().map(|s| s.id.clone()),
                subscription: self.subscription.clone(),
                notify: self.notify,
            });
        }
        let result = self.execute(action).await;
        self.rpc.live = None;
        result
    }

    async fn execute(&mut self, action: Action) -> Result<()> {
        let active = self.current.as_ref().map(|entry| entry.id.as_str());
        match action {
            Action::Reconnect => {}
            Action::DownloadFile { url, file_name } => {
                match self.rpc.download(&url, &file_name).await {
                    Ok(path) => (self.notify)(Update::DownloadSaved(path)),
                    Err(error) => (self.notify)(Update::DownloadFailed(error.message())),
                }
            }
            Action::Refresh => self.refresh().await?,
            Action::ReadSessionTitle { session } => {
                if active != Some(session.as_str()) {
                    return Ok(());
                }
                match self
                    .rpc
                    .call::<SessionTitle>("session.title", json!({"session_id": session}))
                    .await
                {
                    Ok(SessionTitle { title: Some(title) }) => {
                        (self.notify)(Update::Event(crate::protocol::TurnEvent::Named {
                            session_id: session,
                            title,
                        }));
                    }
                    Ok(_) | Err(Failure::Rejected { .. }) => {}
                    Err(error) => return Err(error),
                }
            }
            Action::ResumeCached(session) => {
                if let Some(sub) = self.take_subscription(&session.id) {
                    self.activate(&session.id, sub).await?;
                    *self.current = Some(session.clone());
                    (self.notify)(Update::Resumed(session));
                } else {
                    self.open_session(session).await?;
                }
            }
            Action::Open(session) => self.open_session(session).await?,
            Action::EnterDraft => {
                self.park_current().await?;
            }
            Action::New {
                workdir,
                knowledge_bases,
                model,
                tier,
                effort,
                permission,
                text,
                media,
                move_on,
            } => {
                self.park_current().await?;
                let mut params = json!({});
                if let Some(workdir) = workdir
                    .as_ref()
                    .filter(|workdir| !workdir.trim().is_empty())
                {
                    params["workdir"] = json!(workdir);
                }
                if !knowledge_bases.is_empty() {
                    params["knowledge_bases"] = json!(knowledge_bases);
                }
                let view: SessionOpen = match self.rpc.call("session.create", params).await {
                    Ok(view) => view,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::Failed(error.message()));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                let mut session = Session::new(view.session_id.clone(), "");
                session.workdir = workdir;
                if let Some((model, provider)) = model {
                    match self
                        .rpc
                        .call::<ConfigSet>(
                            "config.set",
                            json!({
                                "key": "model",
                                "value": model,
                                "provider": provider,
                                "session_id": session.id,
                            }),
                        )
                        .await
                    {
                        Ok(reply) if reply.applied => {}
                        Ok(_) => {
                            let detail = crate::i18n::shared("gui.model.refused")
                                .unwrap_or_else(|| {
                                    "Set a model in Settings first - this gateway started without one"
                                        .into()
                                });
                            let notice = crate::i18n::shared_fill(
                                "gui.op.switch_failed",
                                &[("detail", &detail)],
                            );
                            (self.notify)(Update::Toast(notice));
                        }
                        Err(error @ Failure::Rejected { .. }) => {
                            let notice = crate::i18n::shared_fill(
                                "gui.op.switch_failed",
                                &[("detail", &error.message())],
                            );
                            (self.notify)(Update::Toast(notice));
                        }
                        Err(error) => return Err(error),
                    }
                }
                if let Some(mode) = tier {
                    match self
                        .rpc
                        .call::<SessionModeReply>(
                            "session.set_mode",
                            json!({"session_key": session.id, "mode": mode}),
                        )
                        .await
                    {
                        Ok(_) => {}
                        Err(error @ Failure::Rejected { .. }) => {
                            let head = crate::i18n::shared("gui.tier.title")
                                .unwrap_or_else(|| "Mode".into());
                            let notice = crate::i18n::fill(
                                "{a}: {b}",
                                &[("a", &head), ("b", &error.message())],
                            );
                            (self.notify)(Update::Toast(notice));
                        }
                        Err(error) => return Err(error),
                    }
                }
                if let Some(effort) = effort {
                    match self
                        .rpc
                        .call::<SessionEffortReply>(
                            "session.set_effort",
                            json!({"session_key": session.id, "effort": effort}),
                        )
                        .await
                    {
                        Ok(_) => {}
                        Err(error @ Failure::Rejected { .. }) => {
                            let head = crate::i18n::shared("gui.effort.title")
                                .unwrap_or_else(|| "Reasoning effort".into());
                            let notice = crate::i18n::fill(
                                "{a}: {b}",
                                &[("a", &head), ("b", &error.message())],
                            );
                            (self.notify)(Update::Toast(notice));
                        }
                        Err(error) => return Err(error),
                    }
                }
                if let Some(mode) = permission {
                    let applied = match self
                        .rpc
                        .call::<ConfigSet>(
                            "config.set",
                            json!({
                                "key": "permissions.mode",
                                "value": mode,
                                "scope": "session",
                                "session_id": session.id,
                            }),
                        )
                        .await
                    {
                        Ok(reply) => reply.applied,
                        Err(Failure::Rejected { .. }) => false,
                        Err(error) => return Err(error),
                    };
                    if !applied {
                        (self.notify)(Update::Failed(crate::i18n::tr(
                            "Could not save the permission mode; the message was not sent.",
                        )));
                        return Ok(());
                    }
                }
                let session_id = session.id.clone();
                self.open(session, view, false).await?;
                let mut send_params = json!({"session_key": session_id, "content": text.clone()});
                if !media.is_empty() {
                    send_params["media"] = json!(media);
                }
                if let Some(group) = move_on {
                    send_params["move_on"] = json!(group);
                }
                match self.rpc.call::<Sent>("turn.send", send_params).await {
                    Ok(sent) if sent.accepted => (self.notify)(Update::Sent {
                        text,
                        turn: sent.turn_id,
                        injected: false,
                        media,
                    }),
                    Ok(_) => (self.notify)(Update::Failed(
                        "The gateway did not accept the message.".into(),
                    )),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::Failed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::Rename { session, title } => {
                match self
                    .rpc
                    .call::<SessionTitle>(
                        "session.title",
                        json!({"session_id": session, "title": title}),
                    )
                    .await
                {
                    Ok(reply) => {
                        let title = reply.title.unwrap_or(title);
                        if let Some(current) = self.current.as_mut()
                            && current.id == session
                        {
                            current.title.clone_from(&title);
                        }
                        (self.notify)(Update::Renamed { session, title });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::RenameFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::Delete { session } => {
                match self
                    .rpc
                    .call::<SessionDelete>("session.delete", json!({"session_id": session}))
                    .await
                {
                    Ok(reply) => {
                        let removed = !reply.still_on_disk;
                        if removed && reply.deleted.as_deref() == Some(session.as_str()) {
                            self.forget_background(&session).await?;
                            if self
                                .current
                                .as_ref()
                                .is_some_and(|entry| entry.id == session)
                            {
                                if let Some(subscription) = self.subscription.take() {
                                    let _ = self
                                        .rpc
                                        .call::<Value>(
                                            "turn.unsubscribe",
                                            json!({"subscription_id": subscription}),
                                        )
                                        .await;
                                }
                                *self.current = None;
                            }
                        }
                        (self.notify)(Update::Deleted {
                            session,
                            deleted: reply.deleted,
                            still_on_disk: reply.still_on_disk,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::DeleteFailed {
                            session,
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::PinSession { session, pinned } => {
                match self
                    .rpc
                    .call::<SessionPinned>(
                        "session.pin",
                        json!({"session_id": session, "pinned": pinned}),
                    )
                    .await
                {
                    Ok(reply) => {
                        (self.notify)(Update::Pinned {
                            session,
                            pinned: reply.pinned,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::PinFailed {
                            session,
                            pinned,
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::ArchiveSession { session } => {
                match self
                    .rpc
                    .call::<SessionArchive>(
                        "session.archive",
                        json!({"session_id": session, "archived": true}),
                    )
                    .await
                {
                    Ok(reply)
                        if reply.archived && reply.session_key == session && !reply.pending =>
                    {
                        self.forget_background(&session).await?;
                        (self.notify)(Update::Archived { session });
                    }
                    Ok(_) => {
                        let detail = crate::i18n::fill(
                            "session {session} was not archived",
                            &[("session", &session)],
                        );
                        (self.notify)(Update::ArchiveFailed(detail));
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ArchiveFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::BranchSession { session } => {
                match self
                    .rpc
                    .call::<SessionBranch>("session.branch", json!({"session_id": session}))
                    .await
                {
                    Ok(reply) => {
                        (self.notify)(Update::Branched {
                            child: reply.session_id,
                            title: reply.title,
                            messages: reply.message_count,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::BranchFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::Search { query } => {
                let reply: SessionSearch = self
                    .rpc
                    .call("session.search", json!({"query": query, "limit": 20}))
                    .await?;
                (self.notify)(Update::Searched {
                    query,
                    hits: reply.hits,
                    truncated: reply.truncated,
                });
            }
            Action::LoadGeneral => {
                let reply: ConfigGet = self
                    .rpc
                    .call("config.get", json!({"keys": ["language"]}))
                    .await?;
                let language = reply
                    .config
                    .get("language")
                    .and_then(|value| value.as_str())
                    .unwrap_or("en")
                    .to_owned();
                (self.notify)(Update::General { language });
            }
            Action::SetLanguage { language } => {
                match self
                    .rpc
                    .call::<ConfigSet>(
                        "config.set",
                        json!({"key": "language", "value": language.clone()}),
                    )
                    .await
                {
                    Ok(reply) if reply.applied => {
                        (self.notify)(Update::LanguageSet { language });
                    }
                    Ok(_) => {
                        (self.notify)(Update::ActionError {
                            key: "gui.op.lang_failed",
                            detail: "The gateway refused this language change.".into(),
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ActionError {
                            key: "gui.op.lang_failed",
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadUsage { days } => {
                let usage: SettingsUsage = self
                    .rpc
                    .call("settings.usage", json!({"days": days}))
                    .await?;
                (self.notify)(Update::Usage(usage));
            }
            Action::LoadUsageRange { from, to } => {
                match self
                    .rpc
                    .call::<SettingsUsage>("settings.usage", json!({"from": from, "to": to}))
                    .await
                {
                    Ok(usage) => (self.notify)(Update::Usage(usage)),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::Failed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadCron => self.load_cron().await?,
            Action::SetCronEnabled { id, enabled } => {
                match self
                    .rpc
                    .call::<CronEnabled>("cron.set_enabled", json!({"id": id, "enabled": enabled}))
                    .await
                {
                    Ok(reply) => {
                        (self.notify)(Update::CronToggled {
                            id,
                            enabled: reply.enabled,
                        });
                        self.load_cron().await?;
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ActionError {
                            key: "gui.op.action_failed",
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::RunCron { id } => {
                match self
                    .rpc
                    .call::<CronRun>("cron.run_now", json!({"id": id}))
                    .await
                {
                    Ok(_) => {
                        (self.notify)(Update::CronTriggered { id });
                        self.load_cron().await?;
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ActionError {
                            key: "gui.op.trigger_failed",
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::DeleteCron { id } => {
                match self
                    .rpc
                    .call::<CronDeleted>("cron.delete", json!({"id": id}))
                    .await
                {
                    Ok(_) => {
                        (self.notify)(Update::CronDeleted { id });
                        self.load_cron().await?;
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ActionError {
                            key: "gui.op.delete_failed",
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SaveCron {
                id,
                name,
                message,
                kind,
                expr,
                every_seconds,
                at_iso,
            } => {
                let mut params = json!({"name": name, "message": message, "kind": kind});
                if let Some(id) = id {
                    params["id"] = json!(id);
                }
                if let Some(expr) = expr {
                    params["expr"] = json!(expr);
                }
                if let Some(seconds) = every_seconds {
                    params["every_seconds"] = json!(seconds);
                }
                if let Some(at_iso) = at_iso {
                    params["at_iso"] = json!(at_iso);
                }
                match self.rpc.call::<CronSaved>("cron.save", params).await {
                    Ok(reply) => {
                        (self.notify)(Update::CronSaved(reply));
                        self.load_cron().await?;
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ActionError {
                            key: "gui.op.save_failed",
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadCronRuns { id } => {
                match self
                    .rpc
                    .call::<CronRuns>("cron.runs", json!({"id": id}))
                    .await
                {
                    Ok(reply) => {
                        (self.notify)(Update::CronRuns {
                            id,
                            runs: reply.runs,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::CronRuns {
                            id,
                            runs: Vec::new(),
                        });
                        let _ = error;
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::ExportSession => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let reply: SessionExport = self
                    .rpc
                    .call("session.export", json!({"session_id": session}))
                    .await?;
                let reason = if reply.exported {
                    reply
                        .path
                        .as_ref()
                        .map(|path| crate::i18n::fill("Exported to {path}", &[("path", path)]))
                } else {
                    Some(match reply.reason.as_deref() {
                        Some("not_found") => {
                            "This session is not on disk yet. Send a message, then export.".into()
                        }
                        Some("ambiguous") => crate::i18n::fill(
                            "Several sessions match this id: {candidates}",
                            &[("candidates", &reply.candidates.join(", "))],
                        ),
                        Some("write_failed") => {
                            "The gateway could not write the export file.".into()
                        }
                        Some(other) => {
                            crate::i18n::fill("Export failed: {error}", &[("error", other)])
                        }
                        None => "The gateway did not export this session.".into(),
                    })
                };
                (self.notify)(Update::ExportDone {
                    path: reply.path,
                    reason,
                });
            }
            Action::ExportTrajectory => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let turns: TrajectoryTurns = self
                    .rpc
                    .call("trajectory.turns", json!({"session_key": session.clone()}))
                    .await?;
                let trace_ids: Vec<String> = turns
                    .turns
                    .into_iter()
                    .filter(|turn| !turn.in_progress)
                    .map(|turn| turn.trace_id)
                    .collect();
                if trace_ids.is_empty() {
                    (self.notify)(Update::TrajectoryExportStarted {
                        job_id: None,
                        notice: "No completed turns to export yet.".into(),
                    });
                    return Ok(());
                }
                let count = trace_ids.len();
                let file_name = format!("{}.zip", session.replace(':', "_"));
                let job: TrajectoryExportJob = self
                    .rpc
                    .call(
                        "trajectory.export",
                        json!({
                            "session_key": session,
                            "trace_ids": trace_ids,
                            "file_name": file_name,
                        }),
                    )
                    .await?;
                (self.notify)(Update::TrajectoryExportStarted {
                    job_id: Some(job.job_id),
                    notice: crate::i18n::fill(
                        "Export started for {count} turns.",
                        &[("count", &count.to_string())],
                    ),
                });
            }
            Action::CheckTrajectoryExport { job_id } => {
                let status: TrajectoryExportStatus = self
                    .rpc
                    .call("trajectory.export_status", json!({"job_id": job_id}))
                    .await?;
                (self.notify)(Update::TrajectoryExportStatus(Box::new(status)));
            }
            Action::CancelTrajectoryExport { job_id } => {
                let _: Value = self
                    .rpc
                    .call("trajectory.export_cancel", json!({"job_id": job_id}))
                    .await?;
                (self.notify)(Update::TrajectoryExportNotice("Export cancelled.".into()));
            }
            Action::LoadExportTurns { session_key } => {
                self.load_export_turns(session_key).await?;
            }
            Action::StartExport {
                session_key,
                trace_ids,
                file_name,
            } => {
                let params = json!({
                    "session_key": session_key,
                    "trace_ids": trace_ids,
                    "file_name": file_name,
                });
                match self
                    .rpc
                    .call::<TrajectoryExportJob>("trajectory.export", params)
                    .await
                {
                    Ok(job) => {
                        let job_id = job.job_id.clone();
                        (self.notify)(Update::ExportJob {
                            job_id: job_id.clone(),
                        });
                        match self
                            .rpc
                            .call::<TrajectoryExportStatus>(
                                "trajectory.export_status",
                                json!({"job_id": job_id}),
                            )
                            .await
                        {
                            Ok(status) => {
                                (self.notify)(Update::ExportJobStatus(Box::new(status)));
                            }
                            Err(error) if error.code() == Some(-32024) => {
                                (self.notify)(Update::ExportJobGone);
                            }
                            Err(error) => {
                                (self.notify)(Update::ExportJobLost(error.message()));
                            }
                        }
                    }
                    Err(error) => {
                        let invalid = invalid_selection(&error);
                        (self.notify)(Update::ExportRefused(Box::new(ExportRefusal {
                            fault: export_fault(&error, false),
                            invalid,
                            flow_report: false,
                        })));
                    }
                }
            }
            Action::CheckExportStatus { job_id } => {
                match self
                    .rpc
                    .call::<TrajectoryExportStatus>(
                        "trajectory.export_status",
                        json!({"job_id": job_id}),
                    )
                    .await
                {
                    Ok(status) => {
                        (self.notify)(Update::ExportJobStatus(Box::new(status)));
                    }
                    Err(error) if error.code() == Some(-32024) => {
                        (self.notify)(Update::ExportJobGone);
                    }
                    Err(error) => {
                        (self.notify)(Update::ExportJobLost(error.message()));
                    }
                }
            }
            Action::CancelExport { job_id } => {
                let _ = self
                    .rpc
                    .call::<Value>(
                        "trajectory.export_cancel",
                        json!({"job_id": job_id.clone()}),
                    )
                    .await;
            }
            Action::ProbeBugReport => {
                match self
                    .rpc
                    .call_within::<BugReportProbe>("bugreport.probe", json!({}), 8)
                    .await
                {
                    Ok(probe) => (self.notify)(Update::BugProbe(probe)),
                    Err(Failure::Connection(RPC_TIMEOUT)) => {
                        (self.notify)(Update::BugProbeFailed(None))
                    }
                    Err(error) => {
                        (self.notify)(Update::BugProbeFailed(Some(error.message())));
                    }
                }
            }
            Action::StartReport {
                session_key,
                trace_ids,
                problem,
            } => {
                let params = json!({
                    "session_key": session_key,
                    "trace_ids": trace_ids,
                    "problem": problem,
                });
                match self
                    .rpc
                    .call::<BugReportStart>("bugreport.start", params)
                    .await
                {
                    Ok(reply) => {
                        let report_id = reply.report_id;
                        (self.notify)(Update::ReportStarted {
                            report_id: report_id.clone(),
                        });
                        self.refresh_report(report_id).await?;
                    }
                    Err(error) => {
                        let invalid = invalid_selection(&error);
                        (self.notify)(Update::ExportRefused(Box::new(ExportRefusal {
                            fault: export_fault(&error, true),
                            invalid,
                            flow_report: true,
                        })));
                    }
                }
            }
            Action::RefreshReport { report_id } => {
                self.refresh_report(report_id).await?;
            }
            Action::LoadReportItem { report_id, item_id } => {
                match self
                    .rpc
                    .call::<BugReportItemResult>(
                        "bugreport.item",
                        json!({"report_id": report_id, "item_id": item_id.clone()}),
                    )
                    .await
                {
                    Ok(answer) => (self.notify)(Update::ReportItem { item_id, answer }),
                    Err(error) => {
                        (self.notify)(Update::ReportItemFailed {
                            item_id,
                            message: error.message(),
                        });
                    }
                }
            }
            Action::DecideReport {
                report_id,
                decisions,
                acknowledged,
            } => {
                let params = json!({
                    "report_id": report_id,
                    "decisions": decisions,
                    "acknowledged": acknowledged,
                });
                match self
                    .rpc
                    .call::<BugReportOk>("bugreport.decide", params)
                    .await
                {
                    Ok(reply) => {
                        if !reply.ok {
                            (self.notify)(Update::ReportFault(
                                "The gateway did not apply the decisions.".into(),
                            ));
                        } else {
                            self.refresh_report(report_id).await?;
                        }
                    }
                    Err(error) => self.report_act_error(report_id, error).await?,
                }
            }
            Action::UploadReport {
                report_id,
                risk_accepted,
            } => {
                let params = json!({"report_id": report_id, "risk_accepted": risk_accepted});
                match self
                    .rpc
                    .call::<BugReportOk>("bugreport.upload", params)
                    .await
                {
                    Ok(reply) => {
                        if !reply.ok {
                            (self.notify)(Update::ReportFault(
                                "The gateway did not start the upload.".into(),
                            ));
                        } else {
                            self.refresh_report(report_id).await?;
                        }
                    }
                    Err(error) => self.report_act_error(report_id, error).await?,
                }
            }
            Action::RetryUpload { report_id } => {
                match self
                    .rpc
                    .call::<BugReportOk>(
                        "bugreport.retry_upload",
                        json!({"report_id": report_id.clone()}),
                    )
                    .await
                {
                    Ok(reply) => {
                        if !reply.ok {
                            (self.notify)(Update::ReportFault(
                                "The gateway did not retry the upload.".into(),
                            ));
                        } else {
                            self.refresh_report(report_id).await?;
                        }
                    }
                    Err(error) => self.report_act_error(report_id, error).await?,
                }
            }
            Action::CancelReport { report_id } => {
                let _ = self
                    .rpc
                    .call::<Value>("bugreport.cancel", json!({"report_id": report_id.clone()}))
                    .await;
            }
            Action::CheckSetup => {
                let status: SetupStatus = self.rpc.call("setup.status", json!({})).await?;
                (self.notify)(Update::SetupStatus {
                    provider_configured: status.provider_configured,
                });
            }
            Action::ScanOnboard { advance } => {
                let scan = self
                    .rpc
                    .call("import.scan", json!({}))
                    .await
                    .unwrap_or_else(|error| ImportScan {
                        ready: false,
                        platforms: Vec::new(),
                        reason: error.message(),
                    });
                (self.notify)(Update::OnboardScan { scan, advance });
            }
            Action::FinishOnboard { platforms } => {
                if let Ok(reply) = self
                    .rpc
                    .call::<SettingsSet>(
                        "settings.set",
                        json!({"key": "skillForge.router.hub.init", "value": true}),
                    )
                    .await
                    && let Some(warning) = reply.warning
                {
                    (self.notify)(Update::OnboardWarning(warning));
                }
                if !platforms.is_empty() {
                    let result: ImportRun = self
                        .rpc
                        .call(
                            "import.run",
                            json!({"platforms":platforms,"tier":"memory_files"}),
                        )
                        .await?;
                    if !result.started {
                        let message = if result.detail.is_empty() {
                            crate::i18n::tr("import did not start")
                        } else {
                            result.detail
                        };
                        (self.notify)(Update::OnboardRefused(message));
                        return Ok(());
                    }
                    (self.notify)(Update::ImportRun {
                        started: true,
                        total: result.total,
                        detail: result.detail,
                    });
                }
                let _ = self
                    .rpc
                    .call::<SetupStatus>("setup.status", json!({}))
                    .await;
                (self.notify)(Update::OnboardDone);
            }
            Action::LoadArtifacts { seed } => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let reply: DeliverablesList = self
                    .rpc
                    .call("deliverables.list", json!({"session_key": session}))
                    .await?;
                (self.notify)(Update::Artifacts {
                    files: reply.files,
                    emit: !seed,
                });
            }
            Action::LoadDesk { include_completed } => {
                let session = self
                    .current
                    .as_ref()
                    .map(|entry| entry.id.clone())
                    .unwrap_or_default();
                let reply: DeliverablesList = self
                    .rpc
                    .call("deliverables.list", json!({"session_key": session.clone()}))
                    .await?;
                (self.notify)(Update::DeskDeliverables {
                    session,
                    files: reply.files,
                });
                self.include_completed = include_completed;
                self.load_boards().await?;
            }
            Action::LoadDeskFile { pane_id, path } => {
                let session = self
                    .current
                    .as_ref()
                    .map(|entry| entry.id.clone())
                    .unwrap_or_default();
                let mut params = json!({"path": path, "max_bytes": 40_000});
                if !session.is_empty() {
                    params["session"] = json!(session.clone());
                }
                match self.rpc.call::<FsRead>("fs.read", params).await {
                    Ok(reply) => (self.notify)(Update::DeskFile {
                        session,
                        pane_id,
                        content: reply.content,
                        truncated: reply.truncated,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::DeskFileError {
                            session,
                            pane_id,
                            message: workspace_open_failure(&error),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadDeskAgent { pane_id, id } => {
                let session = self
                    .current
                    .as_ref()
                    .map(|entry| entry.id.clone())
                    .unwrap_or_default();
                let params = json!({"id": id, "session_id": session.clone()});
                match self
                    .rpc
                    .call::<SubagentContext>("subagent.context", params)
                    .await
                {
                    Ok(reply) => (self.notify)(Update::DeskAgent {
                        session,
                        pane_id,
                        context: Box::new(reply),
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::DeskAgentFailed {
                            session,
                            pane_id,
                            message: crate::i18n::shared_fill(
                                "gui.op.load_failed",
                                &[("detail", &error.message())],
                            ),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadBrowser => match self.load_browser().await {
                Ok(()) => {}
                Err(Failure::Rejected { code: -32601, .. }) => {
                    (self.notify)(Update::BrowserAbsent);
                }
                Err(error) => return Err(error),
            },
            Action::BrowserWatch { on, width, height } => {
                let mut params = json!({"on": on, "quality": 70});
                if on && width > 0 && height > 0 {
                    params["width"] = json!(width);
                    params["height"] = json!(height);
                }
                match self.rpc.call::<Value>("browser.watch", params).await {
                    Ok(reply) => {
                        (self.notify)(Update::BrowserWatch {
                            supported: true,
                            watching: reply["watching"].as_bool().unwrap_or(false),
                            started: reply["started"].as_bool().unwrap_or(false),
                        });
                    }
                    Err(Failure::Rejected { code: -32601, .. }) => {
                        (self.notify)(Update::BrowserWatch {
                            supported: false,
                            watching: false,
                            started: false,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::BrowserWatch {
                            supported: true,
                            watching: false,
                            started: false,
                        });
                        (self.notify)(Update::BrowserStatus(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::BrowserInput {
                kind,
                x,
                y,
                button,
                count,
                dx,
                dy,
                key,
                text,
            } => {
                let clears_note = kind == "key" || kind == "text";
                let mut params = json!({"kind": kind});
                if let Some(value) = x {
                    params["x"] = json!(value);
                }
                if let Some(value) = y {
                    params["y"] = json!(value);
                }
                if let Some(value) = button {
                    params["button"] = json!(value);
                }
                if let Some(value) = count {
                    params["count"] = json!(value);
                }
                if let Some(value) = dx {
                    params["dx"] = json!(value);
                }
                if let Some(value) = dy {
                    params["dy"] = json!(value);
                }
                if let Some(value) = key {
                    params["key"] = json!(value);
                }
                if let Some(value) = text {
                    params["text"] = json!(value);
                }
                match self.rpc.call::<Value>("browser.input", params).await {
                    Ok(reply) => {
                        if reply["ok"].as_bool() == Some(false) {
                            if let Some(error) = reply["error"].as_str() {
                                (self.notify)(Update::BrowserStatus(error.to_owned()));
                            }
                        } else if clears_note {
                            (self.notify)(Update::BrowserClearNote);
                        }
                    }
                    Err(Failure::Rejected { .. }) => {}
                    Err(error) => return Err(error),
                }
            }
            Action::BrowserOpen { url } => {
                let reply: BrowserState =
                    self.rpc.call("browser.open", json!({"url": url})).await?;
                if reply.ok {
                    self.load_browser().await?;
                } else {
                    self.browser_failed(reply);
                }
            }
            Action::BrowserNav { action } => {
                let reply: BrowserState = self
                    .rpc
                    .call("browser.open", json!({"action": action}))
                    .await?;
                if reply.ok {
                    self.load_browser().await?;
                } else {
                    self.browser_failed(reply);
                }
            }
            Action::BrowserTabs { action, index } => {
                let mut params = json!({"action": action});
                if let Some(index) = index {
                    params["index"] = json!(index);
                }
                let reply: BrowserTabsReply = self.rpc.call("browser.tabs", params).await?;
                if reply.state.ok {
                    self.load_browser().await?;
                } else if reply.state.available == Some(false) {
                    self.browser_failed(reply.state);
                } else {
                    let message = reply
                        .state
                        .error
                        .as_deref()
                        .map(str::trim)
                        .filter(|message| !message.is_empty())
                        .map(str::to_owned)
                        .unwrap_or_else(|| crate::i18n::tr("The browser refused the tab action."));
                    (self.notify)(Update::BrowserStatus(message));
                }
            }
            Action::BrowserMode { headful } => {
                let reply: BrowserState = self
                    .rpc
                    .call("browser.mode", json!({"headful": headful}))
                    .await?;
                if reply.ok {
                    self.load_browser().await?;
                } else {
                    self.browser_failed(reply);
                }
            }
            Action::CloseBrowser => {
                self.rpc.favicons.clear();
                let reply: BrowserState = self.rpc.call("browser.close", json!({})).await?;
                if reply.ok {
                    self.load_browser().await?;
                } else {
                    self.browser_failed(reply);
                }
            }
            Action::LoadChannels => self.load_channels().await?,
            Action::LoadChannelQr { name } => self.load_channel_qr(name).await?,
            Action::ToggleChannel { name, enabled } => {
                let reply: ChannelsConfigure = match self
                    .rpc
                    .call(
                        "channels.configure",
                        json!({"name": name, "fields": {}, "enabled": enabled}),
                    )
                    .await
                {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ChannelStatus(Outcome::Refused(error.message())));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                let outcome = if let Some(refused) = channel_refusal(&reply, enabled) {
                    Outcome::Refused(refused)
                } else {
                    let who = channel_name_text(&name);
                    let state = crate::i18n::shared(if enabled {
                        "gui.conn.enabled"
                    } else {
                        "gui.conn.disabled"
                    })
                    .unwrap_or_else(|| {
                        if enabled {
                            "enabled".into()
                        } else {
                            "disabled".into()
                        }
                    });
                    let applied = reply
                        .outcome
                        .as_deref()
                        .is_some_and(|outcome| !outcome.is_empty() && outcome != "unreachable");
                    let key = if applied {
                        "gui.conn.toggled_now"
                    } else {
                        "gui.conn.toggled"
                    };
                    Outcome::Done(crate::i18n::shared_fill(
                        key,
                        &[("name", &who), ("state", &state)],
                    ))
                };
                (self.notify)(Update::ChannelStatus(outcome));
                self.load_channels().await?;
            }
            Action::SaveChannel { name, fields } => {
                let has_fields = !fields.is_empty();
                let fields: serde_json::Map<String, Value> = fields
                    .into_iter()
                    .map(|(key, value)| (key, Value::String(value)))
                    .collect();
                let reply: ChannelsConfigure = match self
                    .rpc
                    .call(
                        "channels.configure",
                        json!({"name": name, "fields": fields, "enabled": true}),
                    )
                    .await
                {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ChannelSaved(Outcome::Refused(error.message())));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                let outcome = if let Some(refused) = channel_refusal(&reply, true) {
                    Outcome::Refused(refused)
                } else if has_fields {
                    Outcome::Done(crate::i18n::shared_fill(
                        "gui.conn.saved_x",
                        &[("name", &channel_name_text(&name))],
                    ))
                } else {
                    Outcome::Done(String::new())
                };
                (self.notify)(Update::ChannelSaved(outcome));
                self.load_channels().await?;
            }
            Action::LoadImportStatus => self.load_import_status().await?,
            Action::RunImport { platforms, tier } => {
                let reply: ImportRun = self
                    .rpc
                    .call("import.run", json!({"platforms": platforms, "tier": tier}))
                    .await?;
                (self.notify)(Update::ImportRun {
                    started: reply.started,
                    total: reply.total,
                    detail: reply.detail,
                });
                self.load_import_status().await?;
            }
            Action::StopImport => {
                let reply: ImportStop = self.rpc.call("import.stop", json!({})).await?;
                (self.notify)(Update::ImportStopped {
                    stopped: reply.stopped,
                });
                self.load_import_status().await?;
            }
            Action::LoadArchive => self.load_archive().await?,
            Action::SetAutoArchive { enabled } => {
                let value = if enabled { json!(30) } else { Value::Null };
                let reply: SettingsSet = self
                    .rpc
                    .call(
                        "settings.set",
                        json!({"key": "sessions.autoArchiveAfterDays", "value": value}),
                    )
                    .await?;
                self.load_settings_info().await?;
                self.load_archive().await?;
                self.refresh().await?;
                (self.notify)(Update::ArchiveStatus(if reply.applied {
                    if enabled {
                        "Auto-archive is on.".to_owned()
                    } else {
                        "Auto-archive is off.".to_owned()
                    }
                } else {
                    reply
                        .warning
                        .unwrap_or_else(|| "The gateway did not apply the change.".into())
                }));
            }
            Action::RevealPlace { place } => {
                let _: Value = self.rpc.call("fs.reveal", json!({"place": place})).await?;
            }
            Action::RestoreSession { id } => {
                match self
                    .rpc
                    .call::<SessionArchive>(
                        "session.archive",
                        json!({"session_id": id, "archived": false}),
                    )
                    .await
                {
                    Ok(reply) if !reply.archived && reply.session_key == id && !reply.pending => {
                        (self.notify)(Update::ArchiveStatus("Session restored.".into()));
                        self.load_archive().await?;
                        self.refresh().await?;
                    }
                    Ok(_) => {
                        let detail =
                            crate::i18n::fill("session {id} was not restored", &[("id", &id)]);
                        (self.notify)(Update::OperationFailed(detail));
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::OperationFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::UnarchiveSession { id } => {
                match self
                    .rpc
                    .call::<SessionArchive>(
                        "session.archive",
                        json!({"session_id": id, "archived": false}),
                    )
                    .await
                {
                    Ok(reply) if !reply.archived && reply.session_key == id && !reply.pending => {
                        (self.notify)(Update::Restored { id });
                    }
                    Ok(_) => {
                        let detail =
                            crate::i18n::fill("session {id} was not restored", &[("id", &id)]);
                        (self.notify)(Update::RestoreFailed(detail));
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::RestoreFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::DeleteArchived { id } => {
                match self
                    .rpc
                    .call::<SessionDelete>("session.delete", json!({"session_id": id}))
                    .await
                {
                    Ok(reply) if !reply.still_on_disk => {
                        (self.notify)(Update::ArchiveStatus("Session deleted.".into()));
                        self.load_archive().await?;
                    }
                    Ok(_) => {
                        let detail = crate::i18n::shared("gui.sess.delete_kept")
                            .unwrap_or_else(|| "The session file is still on disk".into());
                        (self.notify)(Update::OperationFailed(detail));
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::OperationFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadVersion => {
                let reply: SystemVersion = self.rpc.call("system.version", json!({})).await?;
                (self.notify)(Update::Version {
                    raven: reply.raven_version,
                    server: reply.server_version,
                    schema: reply.schema_version,
                });
                let update_available = reply.update_available.unwrap_or(false);
                (self.notify)(Update::UpdateInfo {
                    update_available,
                    latest_version: if update_available {
                        reply
                            .latest_version
                            .filter(|value| !value.trim().is_empty())
                    } else {
                        None
                    },
                });
            }
            Action::LoadSettingsInfo => self.load_settings_info().await?,
            Action::CheckUpdate => {
                let reply: SystemVersion = self
                    .rpc
                    .call("system.version", json!({"check": true}))
                    .await?;
                (self.notify)(Update::Version {
                    raven: reply.raven_version,
                    server: reply.server_version,
                    schema: reply.schema_version,
                });
                let update_available = reply.update_available.unwrap_or(false);
                (self.notify)(Update::UpdateInfo {
                    update_available,
                    latest_version: if update_available {
                        reply
                            .latest_version
                            .filter(|value| !value.trim().is_empty())
                    } else {
                        None
                    },
                });
            }
            Action::Upgrade { to } => {
                let mut watch_from = None;
                match self
                    .rpc
                    .call::<SystemUpgrade>("system.upgrade", json!({}))
                    .await
                {
                    Ok(reply) => {
                        let target = if reply.to_version.trim().is_empty() {
                            to.unwrap_or_default()
                        } else {
                            reply.to_version
                        };
                        let working = crate::i18n::shared("gui.upg.working")
                            .unwrap_or_else(|| "Upgrading Raven...".into());
                        (self.notify)(Update::UpgradeInfo {
                            message: working,
                            to: target,
                        });
                        watch_from = Some(crate::clock::now_ms());
                    }
                    // The refusal is the card's business: it says what went
                    // wrong and how to recover by hand.
                    Err(Failure::Rejected {
                        detail,
                        data,
                        command,
                        ..
                    }) => {
                        let reason = data
                            .get("reason")
                            .and_then(Value::as_str)
                            .map(str::to_owned);
                        match reason.as_deref() {
                            Some("in_progress") => {
                                let working = crate::i18n::shared("gui.upg.working")
                                    .unwrap_or_else(|| "Upgrading Raven...".into());
                                (self.notify)(Update::UpgradeInfo {
                                    message: working,
                                    to: to.unwrap_or_default(),
                                });
                                watch_from = Some(crate::clock::now_ms());
                            }
                            Some("busy") => {
                                (self.notify)(Update::UpgradeBusy);
                            }
                            _ => {
                                let command = match command {
                                    Command::Named(command) => Some(command),
                                    Command::Default => Some(DEFAULT_UPGRADE_COMMAND.to_owned()),
                                    Command::None => None,
                                };
                                (self.notify)(Update::UpgradeFailed {
                                    reason,
                                    detail,
                                    command,
                                });
                            }
                        }
                    }
                    Err(error) => return Err(error),
                }
                if let Some(since) = watch_from {
                    return self.watch_upgrade(since).await;
                }
            }
            Action::WatchUpgrade { since_ms } => {
                return self.watch_upgrade(since_ms).await;
            }
            Action::LoadExt => self.load_ext().await?,
            Action::ToggleTool { disabled, .. } => {
                match self
                    .rpc
                    .call::<SettingsSet>(
                        "settings.set",
                        json!({"key": "tools.disabledTools", "value": disabled}),
                    )
                    .await
                {
                    Ok(_) => {
                        let notice = crate::i18n::shared("gui.op.saved_next_turn")
                            .unwrap_or_else(|| "Saved. It applies from the next turn.".into());
                        (self.notify)(Update::PluginToast(notice));
                        self.load_ext().await?;
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::OperationFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SetWebVendor { tool, vendor } => {
                let key = if tool == "web_search" {
                    "tools.web.search.provider"
                } else {
                    "tools.web.fetch.provider"
                };
                let Some(reply) = self
                    .plugin_call::<SettingsSet>(
                        "settings.set",
                        json!({"key": key, "value": vendor}),
                    )
                    .await?
                else {
                    return Ok(());
                };
                self.load_settings_info().await?;
                self.load_ext().await?;
                (self.notify)(Update::ExtStatus(if reply.applied {
                    "Saved.".to_owned()
                } else {
                    reply
                        .warning
                        .unwrap_or_else(|| "The gateway did not apply the change.".into())
                }));
            }
            Action::SetWebKeys { writes, cleared } => {
                for (key, value) in writes {
                    if self
                        .plugin_call::<SettingsSet>(
                            "settings.set",
                            json!({"key": key, "value": value}),
                        )
                        .await?
                        .is_none()
                    {
                        return Ok(());
                    }
                }
                (self.notify)(Update::WebKeySaved);
                self.load_settings_info().await?;
                self.load_ext().await?;
                (self.notify)(Update::ExtStatus(if cleared {
                    "Cleared.".into()
                } else {
                    "Saved.".into()
                }));
            }
            Action::ToggleMcp { name, enabled } => {
                if self
                    .plugin_call::<Value>("plug.toggle", json!({"name": name, "enabled": enabled}))
                    .await?
                    .is_none()
                {
                    return Ok(());
                }
                (self.notify)(Update::ExtStatus(if enabled {
                    crate::i18n::fill("Enabled {name}.", &[("name", &name)])
                } else {
                    crate::i18n::fill("Disabled {name}.", &[("name", &name)])
                }));
                self.load_ext().await?;
            }
            Action::RetryMcp { name } => {
                let Some(reply) = self
                    .plugin_call::<PlugReply>("plug.retry", json!({"name": name}))
                    .await?
                else {
                    return Ok(());
                };
                (self.notify)(Update::ExtStatus(crate::i18n::fill(
                    "Retried {name}.",
                    &[("name", &name)],
                )));
                if let Some(url) = reply.mcp.and_then(|server| server.auth_url) {
                    (self.notify)(Update::McpAuth {
                        name,
                        url: Some(url),
                    });
                }
                self.load_ext().await?;
            }
            Action::SignInMcp { name } => {
                let Some(reply) = self
                    .plugin_call::<PlugReply>("plug.auth", json!({"name": name}))
                    .await?
                else {
                    return Ok(());
                };
                (self.notify)(Update::McpAuth {
                    name,
                    url: reply.mcp.and_then(|server| server.auth_url),
                });
                self.load_ext().await?;
            }
            Action::LoadMcpDetail { name } => {
                match self
                    .rpc
                    .call::<PlughubDetailReply>("plughub.detail", json!({"id": name}))
                    .await
                {
                    Ok(reply) => (self.notify)(Update::McpDetail(Box::new(reply))),
                    Err(Failure::Rejected { .. }) => {
                        (self.notify)(Update::McpDetailUnavailable);
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::RevokeMcpAuth { name } => {
                if self
                    .plugin_call::<PlugReply>("plug.revoke", json!({"name": name}))
                    .await?
                    .is_none()
                {
                    return Ok(());
                }
                (self.notify)(Update::ExtStatus(crate::i18n::fill(
                    "Revoked the credential of {name}.",
                    &[("name", name.as_str())],
                )));
                self.load_ext().await?;
            }
            Action::ConfigureMcp { name, form } => {
                let cleared = form
                    .values()
                    .all(|value| value.as_str().is_some_and(|text| text.is_empty()));
                if self
                    .plugin_call::<PlugReply>("plug.configure", json!({"name": name, "form": form}))
                    .await?
                    .is_none()
                {
                    return Ok(());
                }
                (self.notify)(Update::McpFieldSaved);
                (self.notify)(Update::ExtStatus(if cleared {
                    "Cleared the credential.".into()
                } else {
                    "Saved.".into()
                }));
                self.load_ext().await?;
            }
            Action::LoadPackages => self.load_packages().await?,
            Action::LoadProjectSkills { dir } => self.load_project_skills(&dir).await?,
            Action::LoadProjectDirs { path } => {
                let mut params = json!({});
                if let Some(path) = path {
                    params["path"] = json!(path);
                }
                match self.rpc.call::<FsDirsReply>("fs.dirs", params).await {
                    Ok(reply) => (self.notify)(Update::ProjectDirs(Box::new(reply))),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProjectDirsFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::PickProjectDir => {
                match self
                    .rpc
                    .call::<FsPickDirReply>("fs.pick_dir", json!({}))
                    .await
                {
                    Ok(reply) => (self.notify)(Update::ProjectDirPicked {
                        path: reply.path,
                        ok: reply.ok,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProjectDirsFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::HubSearch {
                query,
                category,
                page,
                limit,
                epoch,
                more,
            } => {
                match self
                    .rpc
                    .call::<HubSearchResult>(
                        "skillhub.search",
                        json!({
                            "query": query,
                            "category": category,
                            "page": page,
                            "limit": limit,
                        }),
                    )
                    .await
                {
                    Ok(answer) => (self.notify)(Update::HubSearch {
                        epoch,
                        more,
                        page,
                        answer: Some(answer),
                        error: None,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::HubSearch {
                            epoch,
                            more,
                            page,
                            answer: None,
                            error: Some(error.message()),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::HubStats { epoch } => {
                match self.rpc.call::<HubStats>("skillhub.stats", json!({})).await {
                    Ok(stats) => (self.notify)(Update::HubStats {
                        epoch,
                        stats: Some(stats),
                    }),
                    Err(Failure::Rejected { .. }) => {}
                    Err(error) => return Err(error),
                }
            }
            Action::HubDetail { id, epoch } => {
                match self
                    .rpc
                    .call::<HubDetail>("skillhub.detail", json!({"id": id}))
                    .await
                {
                    Ok(detail) => (self.notify)(Update::HubDetail {
                        epoch,
                        id,
                        detail: Some(Box::new(detail)),
                        error: None,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::HubDetail {
                            epoch,
                            id,
                            detail: None,
                            error: Some(error.message()),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::HubInstall {
                id,
                skill_id,
                name,
                scope,
                project_dir,
                overwrite,
                enable,
            } => {
                let mut params = json!({"id": id, "scope": scope});
                if let Some(dir) = project_dir.as_deref().filter(|dir| !dir.is_empty()) {
                    params["project_dir"] = json!(dir);
                }
                if overwrite {
                    params["overwrite"] = json!(true);
                }
                match self
                    .rpc
                    .call::<HubInstallResult>("skillhub.install", params)
                    .await
                {
                    Ok(result) => {
                        let mut block_name = result.skill_name.clone();
                        if block_name.is_empty() {
                            block_name = self
                                .installed_skill_name(
                                    &scope,
                                    project_dir.as_deref(),
                                    &id,
                                    &skill_id,
                                )
                                .await?
                                .unwrap_or_else(|| {
                                    if result.name.is_empty() {
                                        name.clone()
                                    } else {
                                        result.name.clone()
                                    }
                                });
                        }
                        let action = if enable { "unblock" } else { "block" };
                        match self
                            .rpc
                            .call::<Value>(
                                "skills.manage",
                                json!({"action": action, "query": block_name}),
                            )
                            .await
                        {
                            Ok(_) | Err(Failure::Rejected { .. }) => {}
                            Err(error) => return Err(error),
                        }
                        (self.notify)(Update::HubInstalled {
                            item_id: id,
                            item_skill_id: skill_id,
                            result,
                            block_name,
                            enable,
                        });
                        self.load_ext().await?;
                        if let Some(dir) = project_dir.as_deref().filter(|dir| !dir.is_empty()) {
                            self.load_project_skills(dir).await?;
                        }
                    }
                    Err(Failure::Rejected {
                        detail,
                        data,
                        method,
                        code,
                        ..
                    }) => {
                        let message = if detail.is_empty() {
                            crate::i18n::fill(
                                "The gateway refused {method} ({code}).",
                                &[("method", method), ("code", &code.to_string())],
                            )
                        } else {
                            detail
                        };
                        (self.notify)(Update::HubInstallFailed {
                            item_id: id,
                            message,
                            conflict: data["conflict"].as_bool().unwrap_or(false),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::HubRemove {
                item_id,
                item_name,
                global_name,
                project_name,
                global,
                project,
                project_dir,
            } => {
                let mut removed_global = false;
                let mut removed_project = false;
                let mut error: Option<String> = None;
                if global {
                    match self
                        .rpc
                        .call::<SkillhubRemoveReply>(
                            "skillhub.remove",
                            json!({"name": global_name, "scope": "global"}),
                        )
                        .await
                    {
                        Ok(reply) => removed_global = reply.removed,
                        Err(failure @ Failure::Rejected { .. }) => {
                            error = Some(failure.message());
                        }
                        Err(failure) => return Err(failure),
                    }
                }
                if project && error.is_none() {
                    if let Some(dir) = project_dir.as_deref().filter(|dir| !dir.is_empty()) {
                        match self
                            .rpc
                            .call::<SkillhubRemoveReply>(
                                "skillhub.remove",
                                json!({
                                    "name": project_name,
                                    "scope": "project",
                                    "project_dir": dir,
                                }),
                            )
                            .await
                        {
                            Ok(reply) => removed_project = reply.removed,
                            Err(failure @ Failure::Rejected { .. }) => {
                                error = Some(failure.message());
                            }
                            Err(failure) => return Err(failure),
                        }
                    }
                }
                if removed_global || removed_project {
                    self.load_ext().await?;
                    if let Some(dir) = project_dir.as_deref().filter(|dir| !dir.is_empty()) {
                        self.load_project_skills(dir).await?;
                    }
                }
                (self.notify)(Update::HubRemoved {
                    item_id,
                    item_name,
                    removed_global,
                    removed_project,
                    error,
                });
            }
            Action::InspectSkill { name, project_dir } => {
                let mut params = json!({"action": "inspect", "query": name});
                if let Some(dir) = project_dir {
                    params["project_dir"] = json!(dir);
                }
                if let Some(reply) = self
                    .plugin_call::<SkillDetail>("skills.manage", params)
                    .await?
                {
                    (self.notify)(Update::SkillDetail(reply));
                }
            }
            Action::OpenSkillFile {
                name,
                file,
                project_dir,
            } => {
                if !crate::app::skill_file_allowed(&file) {
                    (self.notify)(Update::Failed(
                        "That file is not inside the skill's folder.".into(),
                    ));
                    return Ok(());
                }
                let label = file.clone();
                let mut params = json!({"action": "open", "query": name, "file": file});
                if let Some(dir) = project_dir {
                    params["project_dir"] = json!(dir);
                }
                if self
                    .plugin_call::<Value>("skills.manage", params)
                    .await?
                    .is_none()
                {
                    return Ok(());
                }
                (self.notify)(Update::ExtStatus(crate::i18n::fill(
                    "Opened {file}.",
                    &[("file", &label)],
                )));
            }
            Action::UninstallSkill { name } => {
                if !crate::app::skill_name_allowed(&name) {
                    (self.notify)(Update::Failed("That skill name cannot be removed.".into()));
                    return Ok(());
                }
                let Some(reply) = self
                    .plugin_call::<SkillhubRemoveReply>(
                        "skillhub.remove",
                        json!({"name": name, "scope": "global"}),
                    )
                    .await?
                else {
                    return Ok(());
                };
                if reply.removed {
                    (self.notify)(Update::SkillUninstalled(if reply.name.is_empty() {
                        name
                    } else {
                        reply.name
                    }));
                    self.load_ext().await?;
                } else {
                    (self.notify)(Update::Failed(crate::i18n::fill(
                        "{name} was not removed.",
                        &[("name", &name)],
                    )));
                }
            }
            Action::SetSkillBlocked {
                name,
                blocked,
                project_dir,
            } => {
                let action = if blocked { "block" } else { "unblock" };
                if self
                    .plugin_call::<Value>("skills.manage", json!({"action": action, "query": name}))
                    .await?
                    .is_none()
                {
                    return Ok(());
                }
                (self.notify)(Update::ExtStatus(if blocked {
                    crate::i18n::fill("Blocked {name}.", &[("name", name.as_str())])
                } else {
                    crate::i18n::fill("Unblocked {name}.", &[("name", name.as_str())])
                }));
                let mut refresh_failure: Option<String> = None;
                if let Err(error) = self.load_ext().await {
                    refresh_failure = Some(error.message());
                }
                if let Some(dir) = project_dir
                    && let Err(error) = self.load_project_skills(&dir).await
                    && refresh_failure.is_none()
                {
                    refresh_failure = Some(error.message());
                }
                if let Some(detail) = refresh_failure {
                    let notice = crate::i18n::shared_fill(
                        "gui.settings.skills.saved_no_refresh",
                        &[("detail", &detail)],
                    );
                    (self.notify)(Update::Toast(notice));
                }
            }
            Action::SetSkillHub { enabled } => {
                let Some(reply) = self
                    .plugin_call::<SettingsSet>(
                        "settings.set",
                        json!({"key": "skillForge.router.hub.enabled", "value": enabled}),
                    )
                    .await?
                else {
                    return Ok(());
                };
                self.load_ext().await?;
                let message = if reply.applied {
                    if enabled {
                        "Skill Hub search is on.".to_owned()
                    } else {
                        "Skill Hub search is off.".to_owned()
                    }
                } else {
                    reply
                        .warning
                        .unwrap_or_else(|| "The gateway did not apply the change.".into())
                };
                (self.notify)(Update::ExtStatus(message));
            }
            Action::SetProjectSkills { enabled } => {
                let Some(reply) = self
                    .plugin_call::<SettingsSet>(
                        "settings.set",
                        json!({"key": "skillForge.projectSkills.enabled", "value": enabled}),
                    )
                    .await?
                else {
                    return Ok(());
                };
                self.load_ext().await?;
                let message = if reply.applied {
                    if enabled {
                        "Project skills are on.".to_owned()
                    } else {
                        "Project skills are off.".to_owned()
                    }
                } else {
                    reply
                        .warning
                        .unwrap_or_else(|| "The gateway did not apply the change.".into())
                };
                (self.notify)(Update::ExtStatus(message));
            }
            Action::SetPackageMcp { name, enabled } => {
                if self
                    .plugin_call::<Value>(
                        "agent_plugins.set_mcp",
                        json!({"name": name, "enabled": enabled}),
                    )
                    .await?
                    .is_none()
                {
                    return Ok(());
                }
                self.load_packages().await?;
            }
            Action::LoadWorkspace { path } => {
                let session = self.current.as_ref().map(|entry| entry.id.clone());
                let mut params = json!({});
                if !path.is_empty() {
                    params["path"] = json!(path);
                }
                if let Some(id) = session {
                    params["session"] = json!(id);
                }
                let reply: FsList = self.rpc.call("fs.list", params).await?;
                (self.notify)(Update::Workspace {
                    root: reply.root,
                    path: reply.path,
                    entries: reply.entries,
                });
            }
            Action::RevealFile { path } => {
                let session = self.current.as_ref().map(|entry| entry.id.clone());
                let mut params = json!({"path": path});
                if let Some(id) = session {
                    params["session"] = json!(id);
                }
                let _reply: FsOkReply = self.rpc.call("fs.reveal", params).await?;
                (self.notify)(Update::WorkspaceNotice("Shown in the file manager.".into()));
            }
            Action::OpenFile { path, app } => {
                let session = self.current.as_ref().map(|entry| entry.id.clone());
                let mut params = json!({"path": path});
                if let Some(id) = session {
                    params["session"] = json!(id);
                }
                if let Some(app) = app {
                    params["app"] = json!(app);
                }
                match self.rpc.call::<FsOkReply>("fs.open", params).await {
                    Ok(_) => (self.notify)(Update::WorkspaceNotice("Opened on the host.".into())),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::WorkspaceNotice(workspace_open_failure(&error)));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::ReadImage { path, session } => {
                let url = self.file_url_for(&path, session.as_deref());
                let (image, error) = match self.rpc.fetch_image(&url).await {
                    Ok(Some(image)) => (Some(image), None),
                    Ok(None) => (None, Some(Failure::picture(None).message())),
                    Err(error @ Failure::Download(_)) => (None, Some(error.message())),
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::WorkspaceImage { path, image, error });
            }
            Action::ReadFilePage {
                path,
                page,
                session,
            } => {
                let url = self.rendered_page_url_for(&path, page, session.as_deref());
                match self.rpc.fetch_page(&url).await {
                    Ok(reply) => {
                        (self.notify)(Update::WorkspacePage {
                            path,
                            page,
                            pages: reply.pages,
                            image: reply.image,
                            error: reply.error,
                            gone: reply.gone,
                        });
                    }
                    Err(error @ Failure::Download(_)) => {
                        (self.notify)(Update::WorkspacePage {
                            path,
                            page,
                            pages: None,
                            image: None,
                            error: Some(error.message()),
                            gone: false,
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::ReadPicture { path } => {
                let url = self.file_url(&path);
                let image = match self.rpc.fetch_image(&url).await {
                    Ok(image) => image,
                    Err(Failure::Download(_)) => None,
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::Picture { path, image });
            }
            Action::ReadFile {
                path,
                session,
                request,
            } => {
                let session =
                    session.or_else(|| self.current.as_ref().map(|entry| entry.id.clone()));
                let mut params = json!({"path": path, "max_bytes": crate::app::MAX_VIEW_BYTES});
                if let Some(id) = session {
                    params["session"] = json!(id);
                }
                match self.rpc.call::<FsRead>("fs.read", params).await {
                    Ok(reply) => {
                        (self.notify)(Update::WorkspaceFile {
                            request,
                            reply: Some(reply),
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        let message = workspace_open_failure(&error);
                        (self.notify)(Update::WorkspaceFileFailed { request, message });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadBoards { include_completed } => {
                self.include_completed = include_completed;
                match self.load_boards().await {
                    Ok(()) => {}
                    Err(Failure::Rejected { .. }) => {
                        (self.notify)(Update::BoardsFailed);
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::CancelTask {
                session_key,
                task_id,
                agent,
                handle,
                epoch,
            } => {
                if active == Some(&session_key) {
                    let result = self
                        .rpc
                        .call::<SubagentStopReply>(
                            "subagent.cancel_instance",
                            json!({
                                "session_key":session_key,"agent":agent,"handle":handle
                            }),
                        )
                        .await
                        .map(|reply| reply.found);
                    self.finish_task_stop(session_key, format!("spawn:{task_id}"), epoch, result)
                        .await?;
                }
            }
            Action::LookupTask(req) => {
                if active == Some(&req.session) {
                    let reply = self
                        .rpc
                        .call::<TaskList>(
                            "tasks.list",
                            json!({"session_key":req.session,"kind":req.kind,"id":req.id}),
                        )
                        .await;
                    let failed = reply.is_err();
                    let row = reply
                        .ok()
                        .and_then(|r| r.tasks.into_iter().next())
                        .map(Box::new);
                    (self.notify)(Update::TaskResult(req, row, failed));
                }
            }
            Action::ReadTaskNode(req) => {
                if active == Some(&req.session) {
                    let rec = if req.kind == "dag" {
                        let params =
                            json!({"session_key":req.session,"run_id":req.task,"node":req.node});
                        self.rpc
                            .call::<DagNodeReply>("dag.node", params)
                            .await
                            .ok()
                            .filter(|r| r.node.run_id == req.task && r.node.node == req.node)
                            .map(|r| crate::app::NodeRecord::from_dag(r.node))
                    } else {
                        self.rpc
                            .call::<SubagentContext>(
                                "subagent.context",
                                json!({"session_id":req.session,"id":req.node}),
                            )
                            .await
                            .ok()
                            .filter(|r| r.id == req.node)
                            .map(|r| crate::app::NodeRecord {
                                messages: r.messages,
                                ..Default::default()
                            })
                    };
                    (self.notify)(Update::TaskRecord(req, rec));
                }
            }
            Action::LoadTasks { epoch } => match self.load_tasks(epoch).await {
                Ok(()) => {}
                Err(Failure::Rejected { code: -32601, .. }) => (self.notify)(Update::Tasks {
                    session: self
                        .current
                        .as_ref()
                        .map(|r| r.id.clone())
                        .unwrap_or_default(),
                    rows: Vec::new(),
                    epoch,
                }),
                Err(Failure::Rejected { .. }) => (self.notify)(Update::TasksFailed(
                    self.current
                        .as_ref()
                        .map(|s| s.id.clone())
                        .unwrap_or_default(),
                )),
                Err(error) => return Err(error),
            },
            Action::LoadRoster => match self.load_roster().await {
                Ok(()) => {}
                Err(Failure::Rejected { .. }) => (self.notify)(Update::Roster(Vec::new())),
                Err(error) => return Err(error),
            },
            Action::SetGroupStatus {
                session,
                group,
                completed,
            } => {
                let status = if completed { "completed" } else { "idle" };
                let reply: Value = self
                    .rpc
                    .call(
                        "tasks.set_group_status",
                        json!({"session_key": session, "group_id": group, "status": status}),
                    )
                    .await?;
                self.board_reply(session, reply);
                (self.notify)(Update::BoardsStatus(if completed {
                    "Task group completed.".into()
                } else {
                    "Task group reopened.".into()
                }));
                self.load_boards().await?;
            }
            Action::LoadTaskBoard { session_key } => {
                match self
                    .rpc
                    .call::<TaskBoardReply>("tasks.board", json!({"session_key":session_key}))
                    .await
                {
                    Ok(board) => {
                        if self.current.as_ref().is_none_or(|r| r.id != session_key)
                            && let Ok(list) = self
                                .rpc
                                .call::<TaskList>("tasks.list", json!({"session_key":session_key}))
                                .await
                        {
                            (self.notify)(Update::ThreadRows {
                                session: session_key.clone(),
                                rows: list.tasks,
                            });
                        }
                        (self.notify)(Update::TaskBoard { session_key, board });
                    }
                    Err(Failure::Rejected { .. }) => {
                        (self.notify)(Update::TaskBoardReadFailed(session_key))
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::IgnoreTaskQuestion {
                session_key,
                group_id,
                step_id,
                question,
            } => {
                let reply: Value = self
                    .rpc
                    .call(
                        "tasks.ignore_question",
                        json!({
                            "session_key": session_key,
                            "group_id": group_id,
                            "step_id": step_id,
                            "question": question,
                        }),
                    )
                    .await?;
                (self.notify)(Update::BoardsStatus("Task question set aside.".into()));
                self.board_reply(session_key, reply);
                self.load_boards().await?;
            }
            Action::LoadDagRuns => self.load_dag_runs().await?,
            Action::LoadDag { run_id } => self.load_dag(run_id).await?,
            Action::LoadDagNode { run_id, node } => {
                let session = self
                    .current
                    .as_ref()
                    .map(|entry| entry.id.clone())
                    .unwrap_or_default();
                let mut params = json!({"run_id": run_id.clone(), "node": node});
                if !session.is_empty() {
                    params["session_key"] = json!(session.clone());
                }
                match self.rpc.call::<DagNodeReply>("dag.node", params).await {
                    Ok(reply) => (self.notify)(Update::DagNode {
                        session,
                        node: Box::new(reply.node),
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::DagNodeFailed {
                            session,
                            run_id,
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::InterruptDag {
                session_key,
                run_id,
                task_epoch,
            } if active == Some(session_key.as_str()) => {
                let result = self.interrupt(&session_key, &run_id).await;
                if let Some(epoch) = task_epoch {
                    self.finish_task_stop(session_key, format!("dag:{run_id}"), epoch, result)
                        .await?;
                } else {
                    let found = result?;
                    (self.notify)(Update::DagStopped {
                        session: session_key,
                        run_id: run_id.clone(),
                        found,
                    });
                    self.load_dag_runs().await?;
                    self.load_dag(run_id).await?;
                }
            }
            Action::LoadMemoryStats => {
                match self
                    .rpc
                    .call::<MemoryStats>("memory.stats", json!({}))
                    .await
                {
                    Ok(reply) => (self.notify)(Update::MemoryStats(reply)),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::MemoryFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadMemory {
                kind,
                query,
                page,
                conversation_id,
            } => {
                let mut params = json!({
                    "kind": kind,
                    "page": page,
                    "page_size": MEMORY_PAGE_SIZE,
                });
                if !query.is_empty() {
                    params["q"] = json!(query);
                }
                if let Some(id) = conversation_id.filter(|id| !id.is_empty()) {
                    params["conversation_id"] = json!(id);
                }
                match self.rpc.call::<MemoryList>("memory.list", params).await {
                    Ok(reply) => (self.notify)(Update::MemoryList {
                        items: reply.items,
                        total: reply.total,
                        next_page: reply.next_page,
                        note: reply.note,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::MemoryFailed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::CheckMemorySwitch { backend } => {
                let status = match self
                    .rpc
                    .call::<MemorySwitchStatus>("memory.switchStatus", json!({}))
                    .await
                {
                    Ok(status) => status,
                    // The probe explains the wait; the write still guards the turn.
                    Err(Failure::Rejected { .. }) => MemorySwitchStatus::default(),
                    Err(error) => return Err(error),
                };
                if status.active {
                    (self.notify)(Update::MemorySwitchWaits { backend });
                } else {
                    self.set_memory_backend(backend).await?;
                }
            }
            Action::SetMemoryBackend { backend } => {
                self.set_memory_backend(backend).await?;
            }
            Action::StartMemoryLocal => {
                match self
                    .rpc
                    .call::<MemoryLocalStart>("memory.startLocal", json!({}))
                    .await
                {
                    Ok(reply) => {
                        let queued = reply.state.as_deref() == Some("queued");
                        (self.notify)(Update::MemoryLocalStarted {
                            ok: reply.ok,
                            detail: reply.detail,
                            queued,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::MemoryLocalStarted {
                            ok: false,
                            detail: Some(error.message()),
                            queued: false,
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SaveMemoryCloudKey { key } => {
                self.save_memory_cloud_key(key).await?;
            }
            Action::LoadKnowledgeBases => {
                let bases: KnowledgeBases =
                    self.rpc.call("knowledge.bases.list", json!({})).await?;
                (self.notify)(Update::KnowledgeBases(bases.bases));
            }
            Action::LoadPermission => {
                let current = self.current.as_ref().map(|session| session.id.clone());
                let mut params = json!({"keys": ["permissions.mode"]});
                if let Some(id) = &current {
                    params["session_id"] = json!(id);
                }
                let reply: ConfigGet = self.rpc.call("config.get", params).await?;
                let mode = reply
                    .config
                    .get("permissions.mode")
                    .and_then(|value| value.as_str())
                    .filter(|value| PERMISSION_TIERS.iter().any(|tier| tier.id == *value))
                    .map(|value| value.to_owned())
                    .unwrap_or_else(|| DEFAULT_PERMISSION.to_owned());
                (self.notify)(Update::Permission { mode });
            }
            Action::ChoosePermission { mode } => {
                let Some(id) = self.current.as_ref().map(|session| session.id.clone()) else {
                    (self.notify)(Update::Failed(
                        "Open a conversation before changing its permission mode.".into(),
                    ));
                    return Ok(());
                };
                let reply: ConfigSet = self
                    .rpc
                    .call(
                        "config.set",
                        json!({
                            "key": "permissions.mode",
                            "value": mode,
                            "scope": "session",
                            "session_id": id,
                        }),
                    )
                    .await?;
                if reply.applied {
                    (self.notify)(Update::Permission { mode });
                } else {
                    (self.notify)(Update::Failed(
                        "Could not save the permission mode; the engine keeps the previous one."
                            .into(),
                    ));
                }
            }
            Action::SetKnowledge { session_id, bases } => {
                let reply: SessionKnowledge = self
                    .rpc
                    .call(
                        "session.set_knowledge",
                        json!({"session_id": session_id, "knowledge_bases": bases}),
                    )
                    .await?;
                (self.notify)(Update::SessionKnowledge {
                    bases: reply.knowledge_bases,
                });
            }
            Action::LoadKnowledge => {
                match self
                    .rpc
                    .call::<KnowledgeStatus>("knowledge.status", json!({}))
                    .await
                {
                    Ok(status) => (self.notify)(Update::KnowledgeStatus(status)),
                    Err(Failure::Rejected { .. }) => {}
                    Err(error) => return Err(error),
                }
                let bases: KnowledgeBases =
                    self.rpc.call("knowledge.bases.list", json!({})).await?;
                (self.notify)(Update::KnowledgeBases(bases.bases));
            }
            Action::LoadKnowledgeDocs { base_id } => {
                self.reload_knowledge_docs(&base_id).await?;
                self.reload_knowledge_folders(&base_id).await;
            }
            Action::SearchKnowledge { base_id, query } => {
                let reply: KnowledgeSearch = self
                    .rpc
                    .call(
                        "knowledge.search",
                        json!({"base_ids": [base_id], "query": query, "top_k": 10}),
                    )
                    .await?;
                (self.notify)(Update::KnowledgeHits(base_id, reply.hits));
            }
            Action::KnowledgePicked { skipped } => (self.notify)(Update::KnowledgePicked(skipped)),
            Action::UploadKnowledgeDocument {
                processed,
                base_id,
                folder_id,
                name,
                content_b64,
            } => {
                if base64_decoded_len(&content_b64) > UPLOAD_MAX_BYTES {
                    (self.notify)(Update::KnowledgeDocumentFailed(
                        "The file exceeds the 100 MB upload limit.".into(),
                    ));
                    return Ok(());
                }
                let session = self
                    .current
                    .as_ref()
                    .map(|entry| entry.id.clone())
                    .unwrap_or_else(|| "tui:".into());
                let put: FsUpload = self
                    .rpc
                    .call(
                        "fs.upload",
                        json!({
                            "name": name,
                            "content_b64": content_b64,
                            "session": session,
                        }),
                    )
                    .await?;
                let added: KnowledgeDocumentReply = self
                    .rpc
                    .call(
                        "knowledge.documents.add",
                        json!({"base_id": base_id, "path": put.abs_path}),
                    )
                    .await?;
                self.index_added_document(&base_id, &folder_id, added)
                    .await?;
                if let Some(done) = processed {
                    let _ = done.send(());
                }
            }
            Action::AddKnowledgeNote {
                base_id,
                folder_id,
                title,
                text,
            } => {
                let added: KnowledgeDocumentReply = self
                    .rpc
                    .call(
                        "knowledge.documents.add_note",
                        json!({"base_id": &base_id, "title": title, "text": text}),
                    )
                    .await?;
                self.index_added_document(&base_id, &folder_id, added)
                    .await?;
            }
            Action::AddKnowledgeUrl {
                base_id,
                url,
                folder_id,
            } => {
                let added: KnowledgeDocumentReply = self
                    .rpc
                    .call(
                        "knowledge.documents.add_url",
                        json!({"base_id": &base_id, "url": url}),
                    )
                    .await?;
                self.index_added_document(&base_id, &folder_id, added)
                    .await?;
            }
            Action::ReindexKnowledgeDoc {
                base_id,
                document_id,
            } => {
                self.index_document(&base_id, &document_id).await?;
            }
            Action::KnowledgeChunks {
                document_id,
                epoch,
                op,
            } => match self.knowledge_chunks(document_id, epoch, op).await {
                Ok(()) => {}
                Err(error @ Failure::Rejected { .. }) => (self.notify)(Update::ChunkFailed {
                    epoch,
                    message: error.message(),
                }),
                Err(error) => return Err(error),
            },
            Action::LoadKnowledgeText { document_id, url } => {
                let text = self
                    .rpc
                    .wire
                    .fetch_knowledge_text(&url)
                    .await
                    .unwrap_or_default();
                (self.notify)(Update::KnowledgeText { document_id, text });
            }
            Action::LoadChunkCrop {
                epoch,
                chunk_id,
                url,
            } => {
                let image = match self.rpc.fetch_image(&url).await {
                    Ok(image) => image,
                    Err(Failure::Download(_)) => None,
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::ChunkCrop {
                    epoch,
                    chunk_id,
                    image,
                });
            }
            Action::MarkKnowledgeBase { base_id, mark } => {
                use crate::app::knowledge::BaseMark;
                let params = match mark {
                    BaseMark::Pin(pinned) => json!({"base_id":base_id,"pinned":pinned}),
                    BaseMark::Star(starred) => json!({"base_id":base_id,"starred":starred}),
                };
                let reply: KnowledgeBaseReply =
                    self.rpc.call("knowledge.bases.settings", params).await?;
                (self.notify)(Update::KnowledgeMarked(reply.base));
            }
            Action::LoadKnowledgePages { document_id } => {
                let reply: KnowledgePagesReply = match self
                    .rpc
                    .call(
                        "knowledge.documents.pages",
                        json!({"document_id": document_id}),
                    )
                    .await
                {
                    Ok(reply) => reply,
                    Err(Failure::Rejected { .. }) => KnowledgePagesReply::default(),
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::KnowledgePages {
                    document_id,
                    pages: reply.pages,
                });
            }
            Action::LoadKnowledgePageImage {
                document_id,
                page,
                url,
            } => {
                let image = self.rpc.fetch_image(&url).await.unwrap_or_default();
                (self.notify)(Update::KnowledgePageImage {
                    document_id,
                    page,
                    image,
                });
            }
            Action::DeleteKnowledgeDoc {
                base_id,
                document_id,
            } => {
                let _: serde_json::Value = self
                    .rpc
                    .call(
                        "knowledge.documents.delete",
                        json!({"document_id": document_id}),
                    )
                    .await?;
                self.reload_knowledge(&base_id).await?;
            }
            Action::CreateKnowledgeBase {
                name,
                description,
                embedding,
            } => {
                let mut params = json!({"name": name, "description": description});
                if !embedding {
                    params["embedding"] = json!(false);
                }
                let reply: KnowledgeBaseReply =
                    self.rpc.call("knowledge.bases.create", params).await?;
                (self.notify)(Update::KnowledgeCreated(reply.base));
            }
            Action::DeleteKnowledgeBase { base_id } => {
                let _: serde_json::Value = self
                    .rpc
                    .call("knowledge.bases.delete", json!({"base_id": base_id}))
                    .await?;
                let bases: KnowledgeBases =
                    self.rpc.call("knowledge.bases.list", json!({})).await?;
                (self.notify)(Update::KnowledgeBases(bases.bases));
            }
            Action::CreateKnowledgeFolder { base_id, name } => {
                let _: serde_json::Value = self
                    .rpc
                    .call(
                        "knowledge.folders.create",
                        json!({"base_id": &base_id, "name": name}),
                    )
                    .await?;
                self.reload_knowledge_folders(&base_id).await;
            }
            Action::DeleteKnowledgeFolder { base_id, folder_id } => {
                let _: serde_json::Value = self
                    .rpc
                    .call("knowledge.folders.delete", json!({"folder_id": folder_id}))
                    .await?;
                self.reload_knowledge(&base_id).await?;
            }
            Action::MoveKnowledgeDocument {
                base_id,
                document_id,
                folder_id,
            } => {
                let _: serde_json::Value = self
                    .rpc
                    .call(
                        "knowledge.documents.move",
                        json!({"document_id": document_id, "folder_id": folder_id}),
                    )
                    .await?;
                self.reload_knowledge(&base_id).await?;
            }
            Action::CreateFolderAndMoveDoc {
                base_id,
                document_id,
                name,
            } => {
                let reply: KnowledgeFolderReply = self
                    .rpc
                    .call(
                        "knowledge.folders.create",
                        json!({"base_id": &base_id, "name": name}),
                    )
                    .await?;
                let _: serde_json::Value = self
                    .rpc
                    .call(
                        "knowledge.documents.move",
                        json!({"document_id": document_id, "folder_id": reply.folder.id}),
                    )
                    .await?;
                self.reload_knowledge(&base_id).await?;
            }
            Action::SaveKnowledgeSettings {
                smart_chunking,
                rename,
                embedding,
                base_id,
                name,
                description,
                top_k,
                chunk_size,
                chunk_overlap,
                table_context_size,
                image_context_size,
                separator,
            } => {
                if rename {
                    let _: serde_json::Value = self
                        .rpc
                        .call(
                            "knowledge.bases.rename",
                            json!({
                                "base_id": &base_id,
                                "name": name,
                                "description": description,
                            }),
                        )
                        .await?;
                }
                let mut params = json!({
                    "smart_chunking": smart_chunking,
                    "base_id": &base_id,
                    "top_k": top_k,
                    "chunk_size": chunk_size,
                    "chunk_overlap": chunk_overlap,
                    "table_context_size": table_context_size,
                    "image_context_size": image_context_size,
                    "separator": separator,
                });
                if let Some((provider, model)) = &embedding {
                    params["embedding_provider"] = json!(provider);
                    params["embedding_model"] = json!(model);
                }
                let _: Value = self.rpc.call("knowledge.bases.settings", params).await?;
                if embedding.is_some_and(|(_, model)| !model.is_empty()) {
                    self.index_pending_documents(&base_id).await?;
                }
                self.reload_knowledge(&base_id).await?;
            }
            Action::LoadDelegations(session) => {
                if active == Some(&session) {
                    let response = self
                        .rpc
                        .call::<crate::protocol::DelegationList>(
                            "subagent.list",
                            json!({"session_id":session}),
                        )
                        .await;
                    let absent = matches!(response, Err(Failure::Rejected { code: -32601, .. }));
                    let items = response.ok().map(|list| list.items);
                    (self.notify)(Update::Delegations {
                        session,
                        items,
                        absent,
                    });
                }
            }
            Action::LoadSubagentInstances => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    (self.notify)(Update::SubagentInstances {
                        instances: Vec::new(),
                        pending_handoff: 0,
                        absent: false,
                    });
                    return Ok(());
                };
                let reply: SubagentInstancesReply = match self
                    .rpc
                    .call("subagents.instances", json!({"session_key": session}))
                    .await
                {
                    Ok(reply) => reply,
                    Err(Failure::Rejected { code: -32601, .. }) => {
                        (self.notify)(Update::SubagentInstances {
                            instances: Vec::new(),
                            pending_handoff: 0,
                            absent: true,
                        });
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::SubagentInstances {
                    instances: reply.instances,
                    pending_handoff: reply.pending_handoff_count,
                    absent: false,
                });
            }
            Action::LoadSubagentInstanceTurns { agent, handle } => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let reply: SubagentInstanceTurnsReply = match self
                    .rpc
                    .call(
                        "subagents.instance.history",
                        json!({"session_key": session.clone(), "agent": agent.clone(), "handle": handle.clone()}),
                    )
                    .await
                {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::SubagentInstanceTurnsFailed {
                            session,
                            agent,
                            handle,
                            message: error.message(),
                        });
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::SubagentInstanceTurns {
                    session,
                    agent,
                    handle,
                    turns: reply.turns,
                });
            }
            Action::ForgetSubagentInstance { agent, handle } => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let reply: SubagentInstanceForgetReply = self
                    .rpc
                    .call(
                        "subagents.instance.forget",
                        json!({"session_key": session, "agent": agent, "handle": handle}),
                    )
                    .await?;
                (self.notify)(Update::SubagentInstanceForgotten {
                    agent,
                    handle,
                    removed: reply.removed,
                });
            }
            Action::SendToInstance {
                session,
                agent,
                handle,
                text,
                media,
            } if active == Some(session.as_str()) => {
                let mut params = json!({
                    "session_key": session,
                    "content": text,
                    "target": {"agent": agent, "handle": handle},
                });
                if !media.is_empty() {
                    params["media"] = json!(media);
                }
                let sent: Sent = match self.rpc.call("turn.send", params).await {
                    Ok(sent) => sent,
                    Err(Failure::Rejected { code: -32003, .. }) => {
                        (self.notify)(Update::InstanceTurnFailed(
                            "This instance is still answering the turn before.".into(),
                        ));
                        return Ok(());
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::InstanceTurnFailed(error.message()));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                if sent.accepted {
                    (self.notify)(Update::InstanceTurnSent { agent, handle });
                } else {
                    (self.notify)(Update::InstanceTurnFailed(
                        "The instance did not take the message.".into(),
                    ));
                }
            }
            Action::StopInstanceTurn {
                session,
                agent,
                handle,
            } if active == Some(session.as_str()) => {
                let params = json!({
                    "session_key": session,
                    "target": {"agent": agent, "handle": handle},
                });
                let reply: Cancelled = match self.rpc.call("turn.cancel", params).await {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::InstanceTurnFailed(error.message()));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                if reply.cancelled {
                    (self.notify)(Update::InstanceTurnStopped { agent, handle });
                } else {
                    (self.notify)(Update::InstanceTurnFailed(
                        "That turn is no longer available to stop.".into(),
                    ));
                }
            }
            Action::LoadSubagentInstanceMode { agent, handle } => {
                let (key_agent, key_handle) = (agent.clone(), handle.clone());
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let reply: SubagentInstanceModeReply = match self
                    .rpc
                    .call(
                        "subagents.instance.set_mode",
                        json!({"session_key": session, "agent": agent, "handle": handle}),
                    )
                    .await
                {
                    Ok(reply) => reply,
                    Err(Failure::Rejected { code: -32601, .. }) => {
                        SubagentInstanceModeReply::default()
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::SubagentInstanceFailed(error.message()));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::SubagentInstanceMode {
                    agent: key_agent,
                    handle: key_handle,
                    reply,
                });
            }
            Action::LoadSubagentInstanceModel { agent, handle } => {
                let (key_agent, key_handle) = (agent.clone(), handle.clone());
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let reply: SubagentInstanceModelReply = match self
                    .rpc
                    .call(
                        "subagents.instance.set_model",
                        json!({"session_key": session, "agent": agent, "handle": handle}),
                    )
                    .await
                {
                    Ok(reply) => reply,
                    Err(Failure::Rejected { code: -32601, .. }) => {
                        SubagentInstanceModelReply::default()
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::SubagentInstanceFailed(error.message()));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::SubagentInstanceModel {
                    agent: key_agent,
                    handle: key_handle,
                    reply,
                });
            }
            Action::SetSubagentInstanceMode {
                agent,
                handle,
                mode,
            } => {
                let (key_agent, key_handle) = (agent.clone(), handle.clone());
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let mut params = json!({"session_key": session, "agent": agent, "handle": handle});
                match &mode {
                    Some(mode) => params["mode"] = json!(mode),
                    None => params["clear"] = json!(true),
                }
                let reply: SubagentInstanceModeReply =
                    match self.rpc.call("subagents.instance.set_mode", params).await {
                        Ok(reply) => reply,
                        Err(error @ Failure::Rejected { .. }) => {
                            let why = instance_failure(
                                &error,
                                "gui.imode.failed",
                                "Could not change this instance's mode",
                            );
                            (self.notify)(Update::SubagentInstanceFailed(why));
                            return Ok(());
                        }
                        Err(error) => return Err(error),
                    };
                (self.notify)(Update::SubagentInstanceMode {
                    agent: key_agent,
                    handle: key_handle,
                    reply,
                });
            }
            Action::SetSubagentInstanceModel {
                agent,
                handle,
                model,
            } => {
                let (key_agent, key_handle) = (agent.clone(), handle.clone());
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let mut params = json!({"session_key": session, "agent": agent, "handle": handle});
                match &model {
                    Some(model) => params["model"] = json!(model),
                    None => params["clear"] = json!(true),
                }
                let reply: SubagentInstanceModelReply =
                    match self.rpc.call("subagents.instance.set_model", params).await {
                        Ok(reply) => reply,
                        Err(error @ Failure::Rejected { .. }) => {
                            let why = instance_failure(
                                &error,
                                "gui.imodel.failed",
                                "Could not change this instance's model",
                            );
                            (self.notify)(Update::SubagentInstanceFailed(why));
                            return Ok(());
                        }
                        Err(error) => return Err(error),
                    };
                (self.notify)(Update::SubagentInstanceModel {
                    agent: key_agent,
                    handle: key_handle,
                    reply,
                });
            }
            Action::CreateSubagentInstance { session, agent } => {
                let reply: SubagentInstanceCreateReply = match self
                    .rpc
                    .call(
                        "subagents.instance.create",
                        json!({"agent": agent, "session_key": session}),
                    )
                    .await
                {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        let why = match &error {
                            Failure::Rejected { detail, .. } if !detail.trim().is_empty() => {
                                detail.clone()
                            }
                            _ => error.message(),
                        };
                        (self.notify)(Update::SubagentInstanceCreateFailed { agent, why });
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::SubagentInstanceCreated(Box::new(reply.instance)));
            }
            Action::LoadExtRoster => {
                self.load_ext_agents(false).await?;
            }

            Action::LoadExtAgents => {
                self.load_ext_agents(true).await?;
            }
            Action::PollExtAgents => {
                self.load_ext_agents(false).await?;
            }
            Action::LoadSubagentPresets => {
                self.load_subagent_presets().await?;
            }
            Action::ConnectPresetOnMachine {
                machine,
                preset,
                remote_cwd,
                generation,
                cancel,
                ceiling_ms,
                grace_ms,
            } => {
                let pending = format!("{preset}@{machine}");
                let mut params = json!({"preset": preset, "machine": machine});
                if !remote_cwd.is_empty() {
                    params["remote_cwd"] = json!(remote_cwd);
                }
                let outcome = self
                    .wait_machine_connect::<AgentWrite>(
                        "subagents.add",
                        params,
                        &pending,
                        cancel,
                        generation,
                        ceiling_ms,
                        grace_ms,
                    )
                    .await?;
                match outcome {
                    ConnectWait::Answered(Ok(reply)) => {
                        let name = if reply.name.is_empty() {
                            pending.clone()
                        } else {
                            reply.name.clone()
                        };
                        (self.notify)(Update::PresetConnected {
                            generation,
                            kind: MachineConnectKind::Connect,
                            name,
                            ok: true,
                            detail: String::new(),
                            cancelled: false,
                            late: false,
                        });
                        self.load_ext_agents(false).await?;
                        self.load_subagent_presets().await?;
                    }
                    ConnectWait::Answered(Err(error)) => {
                        let cancelled = error
                            .data()
                            .and_then(|data| data.get("cancelled"))
                            .and_then(Value::as_bool)
                            .unwrap_or(false);
                        (self.notify)(Update::PresetConnected {
                            generation,
                            kind: MachineConnectKind::Connect,
                            name: pending,
                            ok: false,
                            detail: error.message(),
                            cancelled,
                            late: false,
                        });
                    }
                    ConnectWait::Stopped { stopped, late_id } => {
                        self.rpc.track_late_connect(LateConnect {
                            id: late_id,
                            generation,
                            kind: MachineConnectKind::Connect,
                            name: pending,
                            method: "subagents.add",
                        });
                        (self.notify)(Update::MachineConnectStopped {
                            generation,
                            stopped,
                        });
                    }
                }
            }
            Action::ReconnectPresetOnMachine {
                machine: _,
                name,
                generation,
                cancel,
                ceiling_ms,
                grace_ms,
            } => {
                let params = json!({"name": name, "enabled": true});
                let outcome = self
                    .wait_machine_connect::<Value>(
                        "subagents.toggle",
                        params,
                        &name,
                        cancel,
                        generation,
                        ceiling_ms,
                        grace_ms,
                    )
                    .await?;
                match outcome {
                    ConnectWait::Answered(Ok(_)) => {
                        (self.notify)(Update::PresetConnected {
                            generation,
                            kind: MachineConnectKind::Reconnect,
                            name,
                            ok: true,
                            detail: String::new(),
                            cancelled: false,
                            late: false,
                        });
                        self.load_subagent_presets().await?;
                        self.load_ext_agents(true).await?;
                    }
                    ConnectWait::Answered(Err(error)) => {
                        let cancelled = error
                            .data()
                            .and_then(|data| data.get("cancelled"))
                            .and_then(Value::as_bool)
                            .unwrap_or(false);
                        (self.notify)(Update::PresetConnected {
                            generation,
                            kind: MachineConnectKind::Reconnect,
                            name,
                            ok: false,
                            detail: error.message(),
                            cancelled,
                            late: false,
                        });
                    }
                    ConnectWait::Stopped { stopped, late_id } => {
                        self.rpc.track_late_connect(LateConnect {
                            id: late_id,
                            generation,
                            kind: MachineConnectKind::Reconnect,
                            name,
                            method: "subagents.toggle",
                        });
                        (self.notify)(Update::MachineConnectStopped {
                            generation,
                            stopped,
                        });
                    }
                }
            }
            Action::RescanExtAgents => self.read_agents(true, true).await?,
            Action::MigrateAgent(upgrade) => self.migrate_agent(upgrade).await?,
            Action::SetAgentEffort { name, effort } => {
                let params = match effort {
                    Some(value) => json!({"name":name, "effort":value}),
                    None => json!({"name":name, "clear_effort":true}),
                };
                self.update_agent(name, params, false, false).await?;
            }
            Action::SetAgentModel {
                name,
                model,
                provider,
            } => {
                let mut params = json!({"name":name});
                if let Some(value) = model {
                    params["model"] = json!(value);
                    if let Some(provider) = provider {
                        params["provider"] = json!(provider);
                    }
                } else {
                    params["clear_model"] = json!(true);
                }
                self.update_agent(name, params, true, false).await?;
            }
            Action::InstallAgent { preset } => {
                match self
                    .rpc
                    .call_within::<AgentInstallReply>(
                        "subagents.install",
                        json!({"preset": preset}),
                        120,
                    )
                    .await
                {
                    Ok(reply) => {
                        let (reason, detail) = match &reply.installation {
                            Some(installation) => (
                                installation.reason.clone(),
                                installation
                                    .operation
                                    .as_ref()
                                    .map(|operation| operation.detail.clone())
                                    .unwrap_or_default(),
                            ),
                            None => (String::new(), String::new()),
                        };
                        (self.notify)(Update::AgentInstall {
                            started: reply.started,
                            reason,
                            detail,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::AgentInstall {
                            started: false,
                            reason: String::new(),
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
                self.load_ext_agents(false).await?;
            }
            Action::SaveAgent {
                name,
                connect,
                description,
                api_key,
            } => {
                let mut params = json!({"name": name});
                if let Some(description) = description {
                    params["description"] = json!(description);
                }
                if !api_key.is_empty() {
                    params["api_key"] = json!(api_key);
                }
                self.update_agent(name, params, !api_key.is_empty(), connect)
                    .await?;
            }
            Action::ConnectAgent {
                name,
                preset,
                model,
                description,
                api_key,
                machine,
                remote_cwd,
            } => {
                let mut params = json!({"preset": preset});
                if let Some(value) = model {
                    params["model"] = json!(value);
                }
                if !description.is_empty() {
                    params["description"] = json!(description);
                }
                if !api_key.is_empty() {
                    params["api_key"] = json!(api_key);
                }
                if !machine.is_empty() {
                    params["machine"] = json!(machine);
                }
                if !remote_cwd.is_empty() {
                    params["remote_cwd"] = json!(remote_cwd);
                }
                match self
                    .rpc
                    .call_within::<AgentWrite>("subagents.add", params, 180)
                    .await
                {
                    Ok(_) => (self.notify)(Update::AgentConnected {
                        name,
                        ok: true,
                        detail: String::new(),
                        remedy: None,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::AgentConnected {
                            name,
                            ok: false,
                            detail: error.message(),
                            remedy: error.remedy().cloned(),
                        });
                    }
                    Err(error) => return Err(error),
                }
                self.load_ext_agents(true).await?;
            }
            Action::ToggleAgent { name, enabled } => self.toggle_agent(name, enabled).await?,
            Action::RemoveAgent { name } => {
                match self
                    .rpc
                    .call_within::<AgentWrite>("subagents.remove", json!({"name": name}), 60)
                    .await
                {
                    Ok(reply) => (self.notify)(Update::AgentRemoved {
                        name,
                        ok: reply.removed.unwrap_or(false),
                        detail: String::new(),
                        remedy: None,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::AgentRemoved {
                            name,
                            ok: false,
                            detail: error.message(),
                            remedy: error.remedy().cloned(),
                        });
                    }
                    Err(error) => return Err(error),
                }
                self.load_ext_agents(false).await?;
            }
            Action::RefreshAgentModels {
                name,
                source,
                force,
            } => {
                let params = json!({"name": name, "source": source, "force": force});
                let result = agent_result(
                    self.rpc
                        .call_within::<AgentMenu>("subagents.refresh_models", params, 75)
                        .await,
                )?;
                (self.notify)(Update::AgentModels {
                    name,
                    source,
                    result,
                });
            }
            Action::BuildAgent { name } => {
                let result = agent_result(
                    self.rpc
                        .call::<AgentBuild>("subagents.build", json!({"name": name}))
                        .await,
                )?;
                (self.notify)(Update::AgentBuildChecked { name, result });
            }
            Action::CancelAgentTest { name } => {
                let result = agent_result(
                    self.rpc
                        .call::<Cancelled>("subagents.test_cancel", json!({"name": name}))
                        .await,
                )?;
                (self.notify)(Update::AgentTestCancelled {
                    name,
                    result: result.map(|reply| reply.cancelled),
                });
                self.load_ext_agents(false).await?;
            }
            Action::TestAgent {
                name,
                source,
                cancel,
            } => {
                let verdict = self.rpc.test_agent(&name, &source, cancel).await;
                let measured = verdict.as_ref().is_ok_and(|reply| !reply.cancelled);
                match verdict {
                    Ok(reply) => (self.notify)(Update::AgentTested {
                        name,
                        ok: reply.ok,
                        detail: reply.detail,
                        cancelled: reply.cancelled,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::AgentTested {
                            name,
                            ok: false,
                            detail: error.message(),
                            cancelled: false,
                        });
                    }
                    Err(error) => return Err(error),
                }
                self.load_ext_agents(measured).await?;
            }
            Action::LoadMachines { refresh, id } => {
                self.load_machines(refresh, id).await?;
            }
            Action::LoadLocalKeys => {
                self.load_local_keys().await?;
            }
            Action::AddMachine {
                id,
                name,
                host,
                port,
                user,
                auth,
                key,
                password,
                paths,
            } => {
                let mut params = json!({
                    "id": id,
                    "name": name,
                    "host": host,
                    "user": user,
                    "auth": auth,
                });
                if let Some(port) = port {
                    params["port"] = json!(port);
                }
                if !key.is_empty() {
                    params["key"] = json!(key);
                }
                if !password.is_empty() {
                    params["password"] = json!(password);
                }
                if !paths.is_empty() {
                    params["paths"] = json!(paths);
                }
                let reply: MachineAdded = self.rpc.call("machines.add", params).await?;
                (self.notify)(Update::MachineAdded(Box::new(reply)));
                self.load_machines(false, None).await?;
            }
            Action::InstallMachineNode { id, node_dir } => {
                let mut params = json!({"id": id});
                if !node_dir.is_empty() {
                    params["node_dir"] = json!(node_dir);
                }
                let reply: MachineInstallStarted =
                    self.rpc.call("machines.install_node", params).await?;
                (self.notify)(Update::MachineInstallStarted(Box::new(reply)));
                self.load_machines(false, None).await?;
            }
            Action::MachineDoctor => {
                let reply: MachineProblems = self.rpc.call("machines.doctor", json!({})).await?;
                (self.notify)(Update::MachineProblems(reply.problems));
            }
            Action::RemoveMachine { id } => {
                let reply: MachineRemoved =
                    self.rpc.call("machines.remove", json!({"id": id})).await?;
                (self.notify)(Update::MachineRemoved(Box::new(reply)));
                self.load_machines(false, None).await?;
            }
            Action::LoadTrajectory => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    (self.notify)(Update::TrajectoryEntries {
                        session_key: String::new(),
                        entries: Vec::new(),
                        index_state: Default::default(),
                        epoch: String::new(),
                        revision: 0,
                        next_cursor: None,
                        complete: true,
                    });
                    return Ok(());
                };
                let state: TrajectoryState =
                    match self.rpc.call("trajectory.state", json!({})).await {
                        Ok(state) => state,
                        Err(error @ Failure::Rejected { .. }) => {
                            (self.notify)(Update::TrajectoryFault(error.message()));
                            return Ok(());
                        }
                        Err(error) => return Err(error),
                    };
                (self.notify)(Update::TrajectoryState(state));
                let list: TrajectoryList = match self
                    .rpc
                    .call(
                        "trajectory.list",
                        json!({"session_key": session, "limit": 200}),
                    )
                    .await
                {
                    Ok(list) => list,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::TrajectoryFault(error.message()));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::TrajectoryEntries {
                    session_key: session,
                    entries: list.entries,
                    index_state: list.index_state,
                    epoch: list.epoch,
                    revision: list.snapshot_revision,
                    next_cursor: list.next_cursor,
                    complete: list.complete,
                });
            }
            Action::LoadTrajectoryPage {
                session_key,
                cursor,
            } => match self
                .rpc
                .call::<TrajectoryList>(
                    "trajectory.list",
                    json!({
                        "session_key": session_key,
                        "cursor": cursor,
                        "limit": 200,
                    }),
                )
                .await
            {
                Ok(list) => (self.notify)(Update::TrajectoryPage {
                    entries: list.entries,
                    index_state: list.index_state,
                    epoch: list.epoch,
                    revision: list.snapshot_revision,
                    next_cursor: list.next_cursor,
                    complete: list.complete,
                }),
                Err(Failure::Rejected { code: -32022, .. }) => {
                    (self.notify)(Update::TrajectoryCursorExpired);
                }
                Err(error @ Failure::Rejected { .. }) => {
                    (self.notify)(Update::TrajectoryFault(error.message()));
                }
                Err(error) => return Err(error),
            },
            Action::LoadTrajectoryChanges {
                session_key,
                epoch,
                after_revision,
            } => match self
                .rpc
                .call::<TrajectoryChangesReply>(
                    "trajectory.changes",
                    json!({
                        "session_key": session_key,
                        "epoch": epoch,
                        "after_revision": after_revision,
                        "limit": 500,
                    }),
                )
                .await
            {
                Ok(reply) => (self.notify)(Update::TrajectoryChanges(reply)),
                Err(error @ Failure::Rejected { .. }) => {
                    (self.notify)(Update::TrajectoryFault(error.message()));
                }
                Err(error) => return Err(error),
            },
            Action::LoadTrajectoryDetail {
                session_key,
                request,
                entry_id,
                revision,
            } => {
                match self
                    .rpc
                    .call::<TrajectoryDetail>(
                        "trajectory.detail",
                        json!({
                            "session_key": session_key,
                            "entry_id": entry_id,
                            "entry_revision": revision,
                        }),
                    )
                    .await
                {
                    Ok(detail) => {
                        (self.notify)(Update::TrajectoryDetail {
                            request,
                            detail: Box::new(detail),
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::TrajectoryDetailFailed {
                            request,
                            reason: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadTrajectoryBlock {
                request,
                session_key,
                entry_id,
                entry_revision,
                epoch,
                block_id,
                cursor,
            } => {
                let append = cursor.is_some();
                let mut params = json!({
                    "session_key": session_key,
                    "entry_id": entry_id,
                    "entry_revision": entry_revision,
                    "epoch": epoch,
                    "block_id": block_id,
                });
                if let Some(cursor) = cursor {
                    params["cursor"] = json!(cursor);
                }
                match self
                    .rpc
                    .call::<TrajectoryBlockReply>("trajectory.block", params)
                    .await
                {
                    Ok(reply) => (self.notify)(Update::TrajectoryBlock {
                        request,
                        block_id,
                        renderer: reply.renderer,
                        availability: reply.availability,
                        integrity: reply.integrity,
                        truncated: reply.truncated,
                        total_items: reply.total_items,
                        reason: reply.reason,
                        data: reply.data,
                        next_cursor: reply.next_cursor,
                        append,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::TrajectoryBlockFailed {
                            request,
                            block_id,
                            reason: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadTrajectoryResource {
                request,
                session_key,
                entry_id,
                entry_revision,
                epoch,
                resource,
                cursor,
            } => {
                let block_id = resource.block_id();
                let mut params = json!({
                    "session_key": session_key,
                    "entry_id": entry_id,
                    "entry_revision": entry_revision,
                    "epoch": epoch,
                    "block_id": block_id,
                });
                if let Some(cursor) = cursor {
                    params["cursor"] = json!(cursor);
                }
                match self
                    .rpc
                    .call::<TrajectoryBlockReply>("trajectory.block", params)
                    .await
                {
                    Ok(reply) => (self.notify)(Update::TrajectoryResource {
                        request,
                        resource,
                        entry_id: reply.entry_id,
                        entry_revision: reply.entry_revision,
                        epoch: reply.epoch,
                        renderer: reply.renderer,
                        availability: reply.availability,
                        reason: reply.reason,
                        data: reply.data,
                        next_cursor: reply.next_cursor,
                        total_items: reply.total_items,
                        integrity: reply.integrity,
                        truncated: reply.truncated,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::TrajectoryResourceFailed {
                            request,
                            resource,
                            reason: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadModels => self.read_models(Update::ModelsFailed).await?,
            Action::LoadSessionOptions { model } => self.load_session_options(model).await?,
            Action::SetTier { mode } => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                match self
                    .rpc
                    .call::<SessionModeReply>(
                        "session.set_mode",
                        json!({"session_key": session, "mode": mode}),
                    )
                    .await
                {
                    Ok(reply) => (self.notify)(Update::Tier {
                        mode: reply.mode,
                        options: reply.available_modes,
                    }),
                    Err(Failure::Rejected { .. }) => {
                        let name = crate::app::mode_name(&mode);
                        let notice =
                            crate::i18n::shared_fill("gui.tier.failed", &[("name", &name)]);
                        (self.notify)(Update::Toast(notice));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SetEffort { effort } => {
                let Some(session) = self.current.as_ref().map(|entry| entry.id.clone()) else {
                    return Ok(());
                };
                let picked = effort.clone();
                let params = match effort {
                    Some(effort) => json!({"session_key": session, "effort": effort}),
                    None => json!({"session_key": session, "clear": true}),
                };
                match self
                    .rpc
                    .call::<SessionEffortReply>("session.set_effort", params)
                    .await
                {
                    Ok(reply) => (self.notify)(Update::Effort {
                        effort: reply.effort,
                        default_effort: reply.default_effort,
                        options: reply.options,
                    }),
                    Err(Failure::Rejected { .. }) => {
                        let name = crate::app::effort_name(picked.as_deref().unwrap_or(""));
                        let notice =
                            crate::i18n::shared_fill("gui.effort.failed", &[("name", &name)]);
                        (self.notify)(Update::Toast(notice));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::ChooseModel {
                model,
                provider,
                typed,
            } => {
                if typed {
                    let _: ModelSaveKey = match self
                        .rpc
                        .call("model.add_model", json!({"slug": provider, "model": model}))
                        .await
                    {
                        Ok(reply) => reply,
                        Err(error @ Failure::Rejected { .. }) => {
                            (self.notify)(Update::ModelSwitchFailed(error.message()));
                            return Ok(());
                        }
                        Err(error) => return Err(error),
                    };
                }
                let current = self.current.as_ref().map(|session| session.id.clone());
                let params = match current {
                    Some(id) => json!({
                        "key": "model",
                        "value": model,
                        "provider": provider,
                        "session_id": id,
                    }),
                    None => json!({
                        "key": "model",
                        "value": model,
                        "provider": provider,
                        "scope": "default",
                    }),
                };
                let reply: ConfigSet = match self.rpc.call("config.set", params).await {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ModelSwitchFailed(error.message()));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                if reply.applied {
                    let name = model
                        .rsplit('/')
                        .next()
                        .unwrap_or(model.as_str())
                        .to_owned();
                    let notice =
                        crate::i18n::shared_fill("gui.model.pick_switched", &[("name", &name)]);
                    (self.notify)(Update::ModelChosen { model, provider });
                    (self.notify)(Update::Toast(notice));
                } else {
                    let detail = crate::i18n::shared("gui.model.refused").unwrap_or_else(|| {
                        "Set a model in Settings first - this gateway started without one".into()
                    });
                    (self.notify)(Update::ModelSwitchFailed(detail));
                }
            }
            Action::SaveKey {
                slug,
                vendor,
                key,
                base,
                fields,
            } => {
                let mut check = json!({"slug": slug});
                if !key.is_empty() {
                    check["api_key"] = json!(key);
                }
                if !base.is_empty() {
                    check["api_base"] = json!(base);
                }
                let verdict: Option<ModelCheckKey> =
                    match self.rpc.call("model.check_key", check).await {
                        Ok(reply) => Some(reply),
                        Err(_) => None,
                    };
                if verdict.as_ref().is_some_and(|reply| reply.refused) {
                    let name = if vendor.trim().is_empty() {
                        slug.clone()
                    } else {
                        vendor.clone()
                    };
                    let message = crate::i18n::shared_fill(
                        "gui.settings.providers.key_refused",
                        &[("vendor", &name)],
                    );
                    (self.notify)(Update::ProviderError(Some(message)));
                    return Ok(());
                }
                let mut params = json!({"slug": slug});
                if !key.is_empty() {
                    params["api_key"] = json!(key);
                }
                if !base.is_empty() {
                    params["api_base"] = json!(base);
                }
                let _saved: ModelSaveKey = match self.rpc.call("model.save_key", params).await {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProviderError(Some(error.message())));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                if let Some(reply) = verdict {
                    (self.notify)(Update::ProviderProbed {
                        slug: slug.clone(),
                        probe: Some(reply.probe()),
                    });
                } else {
                    let probe = match self
                        .rpc
                        .call::<ModelFetchModelsReply>(
                            "model.fetch_models",
                            json!({"slug": slug, "verify": true}),
                        )
                        .await
                    {
                        Ok(reply) => Some(probe_from_fetch(&reply)),
                        Err(_) => None,
                    };
                    (self.notify)(Update::ProviderProbed {
                        slug: slug.clone(),
                        probe,
                    });
                }
                if !fields.is_empty() {
                    match self
                        .rpc
                        .call::<Value>(
                            "model.set_fields",
                            json!({"slug": slug.clone(), "fields": fields}),
                        )
                        .await
                    {
                        Ok(_) => {}
                        Err(error @ Failure::Rejected { .. }) => {
                            (self.notify)(Update::ProviderError(Some(error.message())));
                            return Ok(());
                        }
                        Err(error) => return Err(error),
                    }
                }
                self.load_models().await?;
            }
            Action::ProbeProvider { slug } => {
                match self
                    .rpc
                    .call::<ModelFetchModelsReply>(
                        "model.fetch_models",
                        json!({"slug": slug, "verify": true}),
                    )
                    .await
                {
                    Ok(reply) => {
                        let probe = probe_from_fetch(&reply);
                        let ok = reply.status == "ok";
                        (self.notify)(Update::ProviderProbed {
                            slug: slug.clone(),
                            probe: Some(probe),
                        });
                        if ok {
                            self.load_models().await?;
                        }
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        let _ = error;
                        (self.notify)(Update::ProviderProbed { slug, probe: None });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SetProviderFields { slug, fields } => {
                match self
                    .rpc
                    .call::<Value>("model.set_fields", json!({"slug": slug, "fields": fields}))
                    .await
                {
                    Ok(_) => {}
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProviderError(Some(error.message())));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                }
                self.load_models().await?;
                self.load_settings_info().await?;
            }
            Action::AddProviderModelKind { slug, model, kind } => {
                let mut params = json!({"slug": slug, "model": model.clone()});
                if let Some(kind) = kind.as_deref() {
                    if let Value::Object(tags) = role_stated_tags(kind) {
                        for (name, value) in tags {
                            params[name] = value;
                        }
                    }
                }
                match self
                    .rpc
                    .call::<ModelSaveKey>("model.add_model", params)
                    .await
                {
                    Ok(reply) => {
                        (self.notify)(Update::ProviderStatus(crate::i18n::fill(
                            "Added {model} to {name}.",
                            &[("model", &model), ("name", &reply.provider.name)],
                        )));
                        self.load_models().await?;
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProviderError(Some(error.message())));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::CheckKey { slug, key, base } => {
                let mut params = json!({"slug": slug});
                if !key.is_empty() {
                    params["api_key"] = json!(key);
                }
                if !base.is_empty() {
                    params["api_base"] = json!(base);
                }
                let reply: ModelCheckKey = self.rpc.call("model.check_key", params).await?;
                let message = if reply.refused {
                    crate::i18n::fill(
                        "The vendor refused this key ({status}).",
                        &[("status", &reply.status)],
                    )
                } else if reply.ok {
                    "The vendor accepted this key.".into()
                } else if let Some(error) = reply.error {
                    crate::i18n::fill("Key check: {error}", &[("error", &error)])
                } else {
                    crate::i18n::fill("Key check: {status}.", &[("status", &reply.status)])
                };
                (self.notify)(Update::ProviderStatus(message));
            }
            Action::RevealProviderKey { slug } => {
                let reply: ProviderKeyReply = match self
                    .rpc
                    .call("model.reveal_key", json!({"slug": slug}))
                    .await
                {
                    Ok(reply) => reply,
                    Err(Failure::Rejected { .. }) => ProviderKeyReply { api_key: None },
                    Err(error) => return Err(error),
                };
                (self.notify)(Update::ProviderKeyRevealed {
                    slug,
                    api_key: reply.api_key,
                });
            }
            Action::FetchProviderModels { slug } => {
                match self
                    .rpc
                    .call::<ModelFetchModelsReply>("model.fetch_models", json!({"slug": slug}))
                    .await
                {
                    Ok(reply) => {
                        let ok = reply.status == "ok";
                        (self.notify)(Update::ProviderModelsFetched {
                            slug: slug.clone(),
                            models: reply.models,
                            status: reply.status,
                            error: reply.error,
                            refused: reply.refused,
                        });
                        if ok {
                            let _ = self.load_models().await;
                        }
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProviderModelsFetched {
                            slug,
                            models: Vec::new(),
                            status: error.message(),
                            error: None,
                            refused: false,
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::AddProviderModels { slug, models } => {
                let count = models.len();
                match self
                    .rpc
                    .call::<ModelSaveKey>(
                        "model.add_models",
                        json!({"slug": slug, "models": models}),
                    )
                    .await
                {
                    Ok(reply) => (self.notify)(Update::ProviderModelsAdded {
                        slug,
                        name: reply.provider.name,
                        count,
                    }),
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::Failed(error.message()));
                    }
                    Err(error) => return Err(error),
                }
                self.load_models().await?;
            }
            Action::AddProviderModel { slug, model } => {
                let reply: ModelSaveKey = self
                    .rpc
                    .call(
                        "model.add_model",
                        json!({"slug": slug, "model": model.clone()}),
                    )
                    .await?;
                (self.notify)(Update::ProviderStatus(crate::i18n::fill(
                    "Added {model} to {name}.",
                    &[("model", &model), ("name", &reply.provider.name)],
                )));
                self.load_models().await?;
            }
            Action::RemoveProviderModel { slug, model } => {
                let reply: ModelSaveKey = self
                    .rpc
                    .call(
                        "model.remove_model",
                        json!({"slug": slug, "model": model.clone()}),
                    )
                    .await?;
                (self.notify)(Update::ProviderStatus(crate::i18n::fill(
                    "Removed {model} from {name}.",
                    &[("model", &model), ("name", &reply.provider.name)],
                )));
                self.load_models().await?;
            }
            Action::SetProviderBase { slug, base } => {
                let _: Value = self
                    .rpc
                    .call(
                        "model.set_fields",
                        json!({"slug": slug, "fields": {"api_base": base}}),
                    )
                    .await?;
                (self.notify)(Update::ProviderStatus(if base.is_empty() {
                    "Provider address reset.".into()
                } else {
                    "Provider address saved.".into()
                }));
                self.load_models().await?;
                self.load_settings_info().await?;
            }
            Action::SetProviderHeader { slug, name, value } => {
                let mut patch = serde_json::Map::new();
                patch.insert(
                    name.clone(),
                    match value.as_deref() {
                        Some(header) => json!(header),
                        None => Value::Null,
                    },
                );
                let _: Value = self
                    .rpc
                    .call(
                        "model.set_fields",
                        json!({"slug": slug, "fields": {"extra_headers": patch}}),
                    )
                    .await?;
                (self.notify)(Update::ProviderStatus(if value.is_some() {
                    crate::i18n::fill("Saved header {name}.", &[("name", &name)])
                } else {
                    crate::i18n::fill("Removed header {name}.", &[("name", &name)])
                }));
                self.load_models().await?;
                self.load_settings_info().await?;
            }
            Action::SetProviderProtocol {
                slug,
                model,
                protocol,
            } => {
                let reply: ModelSaveKey = self
                    .rpc
                    .call(
                        "model.set_protocol",
                        json!({"slug": slug, "model": model.clone(), "protocol": protocol}),
                    )
                    .await?;
                (self.notify)(Update::ProviderStatus(if protocol == "auto" {
                    crate::i18n::fill("Reset protocol for {model}.", &[("model", &model)])
                } else {
                    crate::i18n::fill(
                        "Saved protocol {protocol} for {model}.",
                        &[("protocol", &protocol), ("model", &model)],
                    )
                }));
                let _ = reply;
                self.load_models().await?;
            }
            Action::OauthLogin { slug } => {
                match self
                    .rpc
                    .call::<OauthLoginReply>("model.oauth_login", json!({"slug": slug}))
                    .await
                {
                    Ok(reply) => {
                        (self.notify)(Update::ProviderOauth {
                            slug,
                            verification_uri: reply.verification_uri,
                            user_code: reply.user_code,
                            expires_in: reply.expires_in,
                            attempt_id: reply.attempt_id,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProviderStatus(error.message()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SetProviderOverlay {
                slug,
                model,
                label,
                description,
                reasoning_efforts,
                clear,
            } => {
                let mut params = json!({"slug": slug, "model": model.clone()});
                if clear {
                    params["label"] = json!("");
                    params["description"] = json!("");
                    params["reasoning_efforts"] = json!([]);
                } else {
                    params["label"] = json!(label);
                    params["description"] = json!(description);
                    params["reasoning_efforts"] = json!(reasoning_efforts);
                }
                let _: ModelSaveKey = self.rpc.call("model.add_model", params).await?;
                (self.notify)(Update::ProviderStatus(if clear {
                    crate::i18n::fill("Cleared display name for {model}.", &[("model", &model)])
                } else {
                    crate::i18n::fill("Saved display name for {model}.", &[("model", &model)])
                }));
                self.load_models().await?;
                self.load_settings_info().await?;
            }
            Action::LoadRoles => self.load_roles().await?,
            Action::SetRole {
                role,
                model,
                provider,
                kind,
                typed,
                media_value,
                disabled_tools,
            } => {
                if typed {
                    let mut params = json!({"slug": provider, "model": model});
                    if let Value::Object(tags) = role_stated_tags(&kind) {
                        for (name, value) in tags {
                            params[name] = value;
                        }
                    }
                    let _: ModelSaveKey = self.rpc.call("model.add_model", params).await?;
                }
                let mut warning = None;
                if role == "chat" {
                    let reply: ConfigSet = self
                        .rpc
                        .call(
                            "config.set",
                            json!({
                                "key": "model",
                                "value": model,
                                "provider": provider,
                                "scope": "default",
                            }),
                        )
                        .await?;
                    if reply.applied && reply.needs_restart {
                        (self.notify)(Update::OnboardRestart);
                    }
                    if !reply.applied {
                        return Err(Failure::Protocol("The gateway refused this model switch."));
                    }
                } else if role == "title" {
                    let first: SettingsSet = self
                        .rpc
                        .call(
                            "settings.set",
                            json!({"key": "sessionTitle.model", "value": model}),
                        )
                        .await?;
                    warning = first.warning;
                    let second: SettingsSet = self
                        .rpc
                        .call(
                            "settings.set",
                            json!({"key": "sessionTitle.provider", "value": provider}),
                        )
                        .await?;
                    if warning.is_none() {
                        warning = second.warning;
                    }
                } else if let Some(_kind) = crate::app::role_media_kind(&role) {
                    let reply: SettingsSet = self
                        .rpc
                        .call(
                            "settings.set",
                            json!({
                                "key": format!("tools.media.{role}"),
                                "value": media_value.unwrap_or_else(|| json!({})),
                            }),
                        )
                        .await?;
                    warning = reply.warning;
                    if let Some(tools) = disabled_tools {
                        let _: SettingsSet = self
                            .rpc
                            .call(
                                "settings.set",
                                json!({"key": "tools.disabledTools", "value": tools}),
                            )
                            .await?;
                    }
                } else if let Some(section) = role_everos_section(&role) {
                    let _: Value = self
                        .rpc
                        .call(
                            "settings.everosSet",
                            json!({"section": section, "model": model, "provider": provider}),
                        )
                        .await?;
                }
                let role_label = crate::i18n::localize(role_name(&role).to_owned());
                let base = crate::i18n::fill(
                    "{role} model set to {model}.",
                    &[("role", &role_label), ("model", &model)],
                );
                let message = match warning {
                    Some(note) => crate::i18n::fill("{a} {b}", &[("a", &base), ("b", &note)]),
                    None => base,
                };
                self.load_roles().await?;
                (self.notify)(Update::RoleSaved(message));
            }
            Action::ClearRole {
                role,
                media_value,
                disabled_tools,
            } => {
                if role == "title" {
                    let _: SettingsSet = self
                        .rpc
                        .call(
                            "settings.set",
                            json!({"key": "sessionTitle.model", "value": null}),
                        )
                        .await?;
                    let _: SettingsSet = self
                        .rpc
                        .call(
                            "settings.set",
                            json!({"key": "sessionTitle.provider", "value": null}),
                        )
                        .await?;
                } else if let Some(_kind) = crate::app::role_media_kind(&role) {
                    let _: SettingsSet = self
                        .rpc
                        .call(
                            "settings.set",
                            json!({
                                "key": format!("tools.media.{role}"),
                                "value": media_value.unwrap_or_else(|| json!({})),
                            }),
                        )
                        .await?;
                    if let Some(tools) = disabled_tools {
                        let _: SettingsSet = self
                            .rpc
                            .call(
                                "settings.set",
                                json!({"key": "tools.disabledTools", "value": tools}),
                            )
                            .await?;
                    }
                } else if let Some(section) = role_everos_section(&role) {
                    let _: Value = self
                        .rpc
                        .call(
                            "settings.everosSet",
                            json!({"section": section, "clear": true}),
                        )
                        .await?;
                }
                self.load_roles().await?;
                let role_label = crate::i18n::localize(role_name(&role).to_owned());
                (self.notify)(Update::RoleSaved(crate::i18n::fill(
                    "Cleared the {role} model.",
                    &[("role", &role_label)],
                )));
            }
            Action::SetChatSetting {
                key,
                value,
                message,
            } => {
                let reply: SettingsSet = self
                    .rpc
                    .call("settings.set", json!({"key": key, "value": value}))
                    .await?;
                let message = match reply.warning {
                    Some(note) => crate::i18n::fill("{a} {b}", &[("a", &message), ("b", &note)]),
                    None => message,
                };
                self.load_roles().await?;
                (self.notify)(Update::RoleSaved(message));
            }
            Action::Disconnect { slug } => {
                let reply: ModelDisconnect = match self
                    .rpc
                    .call("model.disconnect", json!({"slug": slug}))
                    .await
                {
                    Ok(reply) => reply,
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ProviderError(Some(error.message())));
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                let message = if reply.disconnected {
                    "Provider disconnected.".into()
                } else {
                    "Nothing was stored for that provider.".into()
                };
                (self.notify)(Update::ProviderProbed {
                    slug: slug.clone(),
                    probe: None,
                });
                (self.notify)(Update::ProviderStatus(message));
                self.load_models().await?;
                self.load_settings_info().await?;
            }
            Action::Send {
                session,
                text,
                media,
                inject,
                move_on,
            } if active == Some(session.as_str()) => {
                let mut params = json!({"session_key": session, "content": text.clone()});
                if inject {
                    params["busy"] = json!("inject");
                }
                if !media.is_empty() {
                    params["media"] = json!(media);
                }
                // The task group the message moves on, noted on the board
                // before the turn it opens is submitted.
                if let Some(group) = move_on.as_deref() {
                    params["move_on"] = json!(group);
                }
                let failed = |detail: String| {
                    if inject {
                        Update::InjectFailed {
                            session: session.clone(),
                            text: text.clone(),
                            move_on: move_on.clone(),
                            detail,
                        }
                    } else {
                        Update::SendFailed {
                            session: session.clone(),
                            detail,
                        }
                    }
                };
                let result = self.rpc.call::<Sent>("turn.send", params).await;
                match result {
                    Ok(sent) if sent.accepted => {
                        (self.notify)(Update::Sent {
                            text,
                            turn: sent.turn_id,
                            injected: inject,
                            media,
                        });
                    }
                    Ok(_) => {
                        (self.notify)(failed("The gateway did not accept the message.".into()))
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(failed(error.message()));
                    }
                    Err(Failure::Connection(_)) => {
                        (self.notify)(failed("not connected".into()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SlashClear { session } => {
                match self
                    .rpc
                    .call::<SessionCleared>("session.clear", json!({"session_id": session.clone()}))
                    .await
                {
                    Ok(reply) if reply.cleared => {
                        (self.notify)(Update::Cleared { session });
                    }
                    Ok(_) => {
                        (self.notify)(Update::ClearFailed {
                            session,
                            detail: crate::i18n::tr("the conversation was not cleared"),
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::ClearFailed {
                            session,
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::SlashCompress { session, focus } => {
                let mut params = json!({"session_id": session.clone()});
                if let Some(focus) = focus {
                    params["focus_topic"] = json!(focus);
                }
                match self
                    .rpc
                    .call::<SessionCompressed>("session.compress", params)
                    .await
                {
                    Ok(reply) => {
                        let removed = reply.removed;
                        (self.notify)(Update::Compressed {
                            session: session.clone(),
                            removed,
                            before_tokens: reply.before_tokens,
                            after_tokens: reply.after_tokens,
                            noop: reply.summary.noop,
                            headline: reply.summary.headline,
                            note: reply.summary.note,
                        });
                        if removed > 0
                            && self
                                .current
                                .as_ref()
                                .is_some_and(|entry| entry.id == session)
                        {
                            let view: SessionOpen = self
                                .rpc
                                .call("session.resume", json!({"session_id": session}))
                                .await?;
                            (self.notify)(Update::Transcript(view.messages));
                        }
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::CompressFailed {
                            session,
                            detail: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::Stop { session, turn } if active == Some(session.as_str()) => {
                let reply: Cancelled = self
                    .rpc
                    .call(
                        "turn.cancel",
                        json!({"session_key": session, "turn_id": turn}),
                    )
                    .await?;
                if !reply.cancelled {
                    (self.notify)(Update::Failed(
                        "That turn is no longer available to stop.".into(),
                    ));
                }
            }
            Action::Respond {
                session,
                approval,
                decision,
                pattern,
            } if active == Some(session.as_str()) => {
                let pattern = if decision == Decision::AllowAlways {
                    pattern
                } else {
                    String::new()
                };
                let result: ApprovalResult = self.rpc.call("approval.respond", json!({
                    "session_id": session, "approval_id": approval, "choice": decision.wire(), "pattern": pattern
                })).await?;
                if result.ok {
                    (self.notify)(Update::ApprovalClosed {
                        id: approval,
                        reason: String::new(),
                    });
                } else {
                    (self.notify)(Update::ApprovalFailed(approval));
                }
            }
            Action::PickWorkdir => {
                let reply: FsPickDirReply = self.rpc.call("fs.pick_dir", json!({})).await?;
                (self.notify)(Update::WorkdirPicked {
                    path: reply.path,
                    ok: reply.ok,
                });
            }
            Action::UploadImported { name, content_b64 } => {
                self.send_package(name, content_b64, false).await;
            }
            Action::ImportAgain => {
                if let Some((name, content_b64)) = self.last_import.take() {
                    self.send_package(name, content_b64, true).await;
                } else {
                    (self.notify)(Update::ImportFailed("Select the package again.".into()));
                }
            }
            Action::ForgetImported => self.last_import = None,
            Action::Revoke { approval } => {
                let result: ApprovalResult = self
                    .rpc
                    .call(
                        "approval.revoke",
                        json!({
                            "approval_id": approval
                        }),
                    )
                    .await?;
                (self.notify)(Update::ApprovalRevoked {
                    approval,
                    ok: result.ok,
                });
            }
            Action::AnswerClarify {
                request_id,
                answer,
                answers,
            } => {
                let mut params = json!({"request_id": request_id, "answer": answer});
                if let Some(answers) = answers {
                    params["answers"] = json!(answers);
                }
                match self.rpc.call::<AskResult>("clarify.respond", params).await {
                    // Both acceptance and an expired request (ok: false) are terminal.
                    Ok(_) => (self.notify)(Update::ClarifyClosed(request_id)),
                    Err(error @ Failure::Rejected { .. }) => (self.notify)(Update::ClarifyError {
                        request_id,
                        message: error.message(),
                    }),
                    Err(error) => return Err(error),
                }
            }
            Action::SubmitCredential {
                request_id,
                session,
                value,
            } => {
                let unsent = crate::i18n::shared("gui.confirm.cred.unsent")
                    .unwrap_or_else(|| "It could not be sent; try again.".into());
                match self
                    .rpc
                    .call::<AskResult>(
                        "credential.submit",
                        json!({"request_id": request_id, "session_id": session, "value": value}),
                    )
                    .await
                {
                    Ok(reply) if reply.ok => {
                        (self.notify)(Update::AskAnswered(AskKind::Credential));
                    }
                    Ok(reply) => {
                        (self.notify)(Update::AskError(reply.error.unwrap_or(unsent)));
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::AskError(error.message()));
                    }
                    Err(error) => {
                        (self.notify)(Update::AskError(unsent));
                        return Err(error);
                    }
                }
            }
            Action::SkipCredential {
                request_id,
                session,
            } => {
                let reply: AskResult = self
                    .rpc
                    .call(
                        "credential.skip",
                        json!({"request_id": request_id, "session_id": session}),
                    )
                    .await?;
                if reply.ok {
                    (self.notify)(Update::AskAnswered(AskKind::Credential));
                } else {
                    (self.notify)(Update::AskError(
                        "This credential request is no longer open.".into(),
                    ));
                }
            }
            Action::AnswerConfirm { request_id, answer } => {
                let reply: AskResult = self
                    .rpc
                    .call(
                        "confirm.respond",
                        json!({"request_id": request_id, "answer": answer}),
                    )
                    .await?;
                if reply.ok {
                    (self.notify)(Update::AskAnswered(AskKind::Confirm));
                } else {
                    (self.notify)(Update::AskError(
                        "This confirmation is no longer open.".into(),
                    ));
                }
            }
            Action::UploadAttachment {
                name,
                content_b64,
                size,
            } => {
                if base64_decoded_len(&content_b64) > UPLOAD_MAX_BYTES {
                    let megabytes = |bytes: usize| format!("{:.1} MB", bytes as f64 / 1_048_576.0);
                    let message = crate::i18n::shared_fill(
                        "gui.att.too_big",
                        &[
                            ("name", &name),
                            ("size", &megabytes(base64_decoded_len(&content_b64))),
                            ("limit", &megabytes(UPLOAD_MAX_BYTES)),
                        ],
                    );
                    (self.notify)(Update::AttachmentFailed { name, message });
                    return Ok(());
                }
                let session = self
                    .current
                    .as_ref()
                    .map(|entry| entry.id.clone())
                    .unwrap_or_else(|| "tui:".into());
                (self.notify)(Update::AttachmentStarted {
                    name: name.clone(),
                    size,
                });
                match self
                    .rpc
                    .call::<FsUpload>(
                        "fs.upload",
                        json!({
                            "name": name.clone(),
                            "content_b64": content_b64,
                            "session": session,
                        }),
                    )
                    .await
                {
                    Ok(reply) => {
                        let path = if reply.abs_path.is_empty() {
                            reply.path
                        } else {
                            reply.abs_path
                        };
                        (self.notify)(Update::AttachmentUploaded {
                            name,
                            path,
                            size: reply.size,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::AttachmentFailed {
                            name,
                            message: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::AttachmentRejected { name, message } => {
                (self.notify)(Update::AttachmentFailed { name, message });
            }
            Action::ImportRejected { message } => {
                (self.notify)(Update::ImportRejected(message));
            }
            Action::LoadTemplates => {
                let reply: DeckTemplatesListReply = match self
                    .rpc
                    .call("deck.templates.list", json!({"covers": true}))
                    .await
                {
                    Ok(reply) => reply,
                    Err(Failure::Rejected { .. }) => {
                        (self.notify)(Update::Templates {
                            templates: Vec::new(),
                            available: false,
                            pending: false,
                        });
                        return Ok(());
                    }
                    Err(error) => return Err(error),
                };
                let templates = reply
                    .templates
                    .into_iter()
                    .map(|row| TemplateEntry {
                        name: row.name,
                        label: row.label,
                        size: row.size,
                        cover: row.cover.as_deref().and_then(decode_data_url_image),
                    })
                    .collect();
                (self.notify)(Update::Templates {
                    templates,
                    available: reply.available,
                    pending: reply.pending,
                });
            }
            Action::OpenTemplatePages { name } => {
                match self
                    .rpc
                    .call::<DeckTemplatePagesReply>(
                        "deck.templates.pages",
                        json!({"name": name.clone()}),
                    )
                    .await
                {
                    Ok(reply) => {
                        let pages = reply
                            .pages
                            .iter()
                            .filter_map(|url| decode_data_url_image(url))
                            .collect();
                        (self.notify)(Update::TemplatePages { name, pages });
                    }
                    Err(Failure::Rejected { .. }) => {
                        (self.notify)(Update::TemplatePages {
                            name,
                            pages: Vec::new(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::PickTemplate {
                name,
                attachment_name,
            } => {
                let session = self
                    .current
                    .as_ref()
                    .map(|entry| entry.id.clone())
                    .unwrap_or_else(|| "tui:".into());
                match self
                    .rpc
                    .call::<DeckTemplatePickReply>(
                        "deck.templates.pick",
                        json!({"name": name, "session": session}),
                    )
                    .await
                {
                    Ok(reply) => {
                        let path = if reply.abs_path.is_empty() {
                            reply.path
                        } else {
                            reply.abs_path
                        };
                        (self.notify)(Update::AttachmentUploaded {
                            name: attachment_name,
                            path,
                            size: reply.size,
                        });
                    }
                    Err(error @ Failure::Rejected { .. }) => {
                        (self.notify)(Update::TemplateFailed {
                            name,
                            attachment_name,
                            message: error.message(),
                        });
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::LoadHistory => {
                match self
                    .rpc
                    .call::<InputHistoryList>("input.history.list", json!({"limit": 1000}))
                    .await
                {
                    Ok(reply) => (self.notify)(Update::History(reply.entries)),
                    Err(Failure::Rejected { .. }) => {
                        (self.notify)(Update::History(Vec::new()));
                    }
                    Err(error) => return Err(error),
                }
            }
            Action::AppendHistory { text } => {
                match self
                    .rpc
                    .call::<Value>("input.history.append", json!({"text": text}))
                    .await
                {
                    Ok(_) => {}
                    Err(Failure::Rejected { .. }) => {}
                    Err(error) => return Err(error),
                }
            }
            _ => (self.notify)(Update::Failed(
                "The action belongs to a different session.".into(),
            )),
        }
        Ok(())
    }

    pub async fn drive(&mut self, actions: &mut mpsc::UnboundedReceiver<Action>) -> Result<()> {
        self.refresh().await?;
        if let Some(session) = self.current.clone() {
            let view = self.resume(&session.id).await?;
            self.open(session, view, true).await?;
        }
        self.flush();
        self.ready = true;
        (self.notify)(Update::Connected);
        loop {
            tokio::select! {
                action = actions.recv() => {
                    let Some(action) = action else { return Ok(()) };
                    match self.act(action).await {
                        Ok(()) => {}
                        Err(error @ Failure::Rejected { .. }) => (self.notify)(Update::Failed(error.message())),
                        Err(error) => return Err(error),
                    }
                    self.drain_late_connect().await?;
                    self.flush();
                }
                frame = self.rpc.receive() => {
                    match frame? {
                        Incoming::Message(frame) => {
                            if self.rpc.capture_late_reply(&frame) {
                            } else if let Some(push) = self.rpc.background_message(frame) {
                                self.push(push);
                            }
                            self.drain_late_connect().await?;
                        }
                        Incoming::Frame(frame) => self.push_binary_frame(frame),
                    }
                }
            }
        }
    }
}

#[cfg(all(test, not(target_arch = "wasm32")))]
mod action_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_is_encoded_for_the_query() {
        assert_eq!(
            encode_query("/work/raven/notes.md"),
            "%2Fwork%2Fraven%2Fnotes.md"
        );
        assert_eq!(encode_query("a b&c=d"), "a%20b%26c%3Dd");
    }

    #[test]
    fn decodes_a_data_url_cover() {
        let jpeg = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARASEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAABAAIDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDiKKKK0IP/2Q==";
        let url = format!("data:image/jpeg;base64,{jpeg}");
        let (width, height, rgba) = decode_data_url_image(&url).expect("data URL decodes");
        assert_eq!((width, height), (2, 1));
        assert_eq!(rgba.len(), 8);
    }

    #[test]
    fn decodes_a_png_data_url() {
        let png = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFElEQVR4nGMQEBD4/+HDh/8MMAYATHQJ/VjECjQAAAAASUVORK5CYII=";
        let url = format!("data:image/png;base64,{png}");
        let (width, height, rgba) = decode_data_url_image(&url).expect("the PNG decodes");
        assert_eq!((width, height), (2, 2));
        assert_eq!(rgba.len(), 16);
    }

    #[test]
    fn a_refusal_names_the_command_that_recovers_from_it() {
        assert_eq!(
            refusal_command(&json!({"command": "raven serve --reinstall"})),
            Command::Named("raven serve --reinstall".to_owned())
        );
        assert_eq!(refusal_command(&json!({"command": null})), Command::None);
        assert_eq!(refusal_command(&json!({})), Command::Default);
    }

    #[test]
    fn counts_base64_decoded_size() {
        assert_eq!(base64_decoded_len("aGVsbG8="), 5);
        assert_eq!(base64_decoded_len("YQ=="), 1);
        assert_eq!(base64_decoded_len(""), 0);
    }

    #[test]
    fn decodes_a_binary_browser_frame() {
        let head = br#"{"url":"https://example.test/live","title":"Live","loading":true,"vw":1000,"vh":340}"#;
        let mut packet = b"RVF1".to_vec();
        packet.extend_from_slice(&(head.len() as u32).to_be_bytes());
        packet.extend_from_slice(head);
        packet.extend_from_slice(&[0xff, 0xd8, 0xff, 0x00]);
        let frame = decode_binary_browser_frame(&packet).expect("binary frame decodes");
        assert_eq!(frame.url.as_deref(), Some("https://example.test/live"));
        assert_eq!(frame.title.as_deref(), Some("Live"));
        assert_eq!(frame.loading, Some(true));
        assert_eq!((frame.vw, frame.vh), (Some(1000), Some(340)));
        assert_eq!(frame.jpeg, vec![0xff, 0xd8, 0xff, 0x00]);
        assert!(decode_binary_browser_frame(b"NOPE\0\0\0\0").is_none());
        assert!(decode_binary_browser_frame(&packet[..packet.len() - 5]).is_none());
        assert!(decode_binary_browser_frame(&packet[..12]).is_none());
    }

    #[test]
    fn decodes_a_browser_frame() {
        let jpeg = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARASEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAABAAIDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDiKKKK0IP/2Q==";
        let (width, height, rgba) = decode_browser_jpeg(jpeg).expect("jpeg decodes");
        assert_eq!((width, height), (2, 1));
        assert_eq!(rgba.len(), 8);
    }
}

#[cfg(test)]
mod upgrade_watch_tests {
    use super::*;

    fn report(fields: &[(&str, f64)], phase: &str, message: Option<&str>) -> UpgradeStatus {
        let mut status = UpgradeStatus {
            phase: phase.into(),
            message: message.map(str::to_owned),
            ..Default::default()
        };
        for (name, value) in fields {
            match *name {
                "done" => status.done = *value,
                "total" => status.total = *value,
                "rate" => status.rate = *value,
                _ => {}
            }
        }
        status
    }

    #[test]
    fn the_helper_report_says_how_much_the_download_has_and_how_fast() {
        let seen = describe_upgrade_status(&report(
            &[
                ("done", 18.4 * 1_048_576.0),
                ("total", 71.6 * 1_048_576.0),
                ("rate", 52.0 * 1024.0),
            ],
            "downloading",
            None,
        ));
        assert_eq!(
            seen.0,
            crate::i18n::shared_fill(
                "gui.upg.phase.download",
                &[("progress", "18.4 / 71.6 MiB \u{b7} 52 KB/s")]
            )
        );
        assert!((seen.1.expect("fraction") - 18.4 / 71.6).abs() < 0.0001);

        let unknown =
            describe_upgrade_status(&report(&[("done", 3.0 * 1_048_576.0)], "downloading", None));
        assert_eq!(
            unknown.0,
            crate::i18n::shared_fill("gui.upg.phase.download", &[("progress", "3.0 MiB")])
        );
        assert!(unknown.1.is_none());

        let installing = describe_upgrade_status(&report(
            &[("done", 9.0), ("total", 9.0)],
            "installing",
            None,
        ));
        assert_eq!(
            installing.0,
            crate::i18n::shared("gui.upg.phase.install").expect("install phrase")
        );
        assert!(installing.1.is_none());

        let starting = describe_upgrade_status(&report(&[], "starting", None));
        assert_eq!(
            starting.0,
            crate::i18n::shared("gui.upg.working").expect("working phrase")
        );
        assert!(starting.1.is_none());
    }

    #[test]
    fn the_status_parser_only_trusts_a_helper_report() {
        assert!(parse_upgrade_status("not json").is_none());
        assert!(parse_upgrade_status(r#"{"upgrading":false,"phase":"downloading"}"#).is_none());
        let parsed = parse_upgrade_status(
            r#"{"upgrading":true,"phase":"downloading","done":50,"total":100,"rate":7,"message":null}"#,
        )
        .expect("the helper report parses");
        assert_eq!(parsed.phase, "downloading");
        assert_eq!((parsed.done, parsed.total, parsed.rate), (50.0, 100.0, 7.0));
        assert!(parsed.message.is_none());
        let failed = parse_upgrade_status(
            r#"{"upgrading":true,"phase":"failed","message":"uv exited with status 1."}"#,
        )
        .expect("the failed report parses");
        assert_eq!(failed.message.as_deref(), Some("uv exited with status 1."));
    }

    #[test]
    fn the_watcher_reports_progress_and_only_moves_the_ceiling_on_change() {
        let mut watch = UpgradeWatch::new(0);
        let downloading = report(&[("done", 5.0), ("total", 100.0)], "downloading", None);
        match watch.tick(10, Some(downloading.clone()), None) {
            WatchStep::Measure {
                progress,
                moved,
                wait,
                ..
            } => {
                assert_eq!(progress, Some(0.05));
                assert!(moved);
                assert_eq!(wait, 1000);
            }
            other => panic!("expected a measurement, got {other:?}"),
        }
        match watch.tick(1010, Some(downloading.clone()), None) {
            WatchStep::Measure { moved, .. } => assert!(!moved, "the same bytes do not move"),
            other => panic!("expected a measurement, got {other:?}"),
        }
        let more = report(&[("done", 6.0), ("total", 100.0)], "downloading", None);
        match watch.tick(2010, Some(more), None) {
            WatchStep::Measure { moved, .. } => assert!(moved, "more bytes move the deadline"),
            other => panic!("expected a measurement, got {other:?}"),
        }
        let installing = report(&[("done", 100.0), ("total", 100.0)], "installing", None);
        match watch.tick(3010, Some(installing), None) {
            WatchStep::Measure {
                text,
                progress,
                moved,
                ..
            } => {
                assert_eq!(
                    text,
                    crate::i18n::shared("gui.upg.phase.install").expect("install phrase")
                );
                assert!(progress.is_none());
                assert!(
                    moved,
                    "a new phase is progress even when the bytes stay put"
                );
            }
            other => panic!("expected a measurement, got {other:?}"),
        }
    }

    #[test]
    fn the_watcher_surfaces_a_helper_failure() {
        let mut watch = UpgradeWatch::new(0);
        let failed = report(&[], "failed", Some("uv exited with status 1."));
        assert_eq!(
            watch.tick(10, Some(failed), None),
            WatchStep::Failed {
                text: crate::i18n::shared("gui.upg.failed").expect("failed phrase"),
                detail: "uv exited with status 1.".into(),
            }
        );
        let mut blank = UpgradeWatch::new(0);
        assert_eq!(
            blank.tick(10, Some(report(&[], "failed", None)), None),
            WatchStep::Failed {
                text: crate::i18n::shared("gui.upg.failed").expect("failed phrase"),
                detail: String::new(),
            }
        );
    }

    #[test]
    fn the_watcher_waits_out_a_restart_and_reads_the_gateway_root() {
        let mut watch = UpgradeWatch::new(0);
        assert_eq!(
            watch.tick(10, None, Some(RootProbe::Unreachable)),
            WatchStep::Wait(1500)
        );
        assert_eq!(
            watch.tick(20, None, Some(RootProbe::Ready)),
            WatchStep::Done
        );
        assert_eq!(
            watch.tick(30, None, Some(RootProbe::Unauthorized)),
            WatchStep::Failed {
                text: crate::i18n::shared("gui.upg.reauth").expect("reauth phrase"),
                detail: String::new(),
            }
        );
        let mut seen = UpgradeWatch::new(0);
        let status = report(&[("done", 1.0), ("total", 2.0)], "downloading", None);
        assert!(matches!(
            seen.tick(10, Some(status), None),
            WatchStep::Measure { .. }
        ));
        assert_eq!(
            seen.tick(20, None, Some(RootProbe::Unavailable)),
            WatchStep::Measure {
                text: crate::i18n::shared("gui.upg.phase.restart").expect("restart phrase"),
                progress: None,
                moved: false,
                wait: 1500,
            }
        );
        assert_eq!(seen.tick(30, None, Some(RootProbe::Ready)), WatchStep::Done);
    }

    #[test]
    fn the_watcher_gives_up_only_after_twenty_minutes_without_movement() {
        let mut silent = UpgradeWatch::new(0);
        assert_eq!(
            silent.tick(1_000, None, Some(RootProbe::Unreachable)),
            WatchStep::Wait(1500)
        );
        assert!(matches!(
            silent.tick(UpgradeWatch::CEILING_MS + 1, None, None),
            WatchStep::Failed { .. }
        ));

        let mut moving = UpgradeWatch::new(0);
        let first = report(&[("done", 1.0), ("total", 10.0)], "downloading", None);
        assert!(matches!(
            moving.tick(10, Some(first), None),
            WatchStep::Measure { .. }
        ));
        let later = report(&[("done", 2.0), ("total", 10.0)], "downloading", None);
        // Fifteen minutes later the download moved, so the ceiling starts over.
        assert!(matches!(
            moving.tick(15 * 60 * 1000, Some(later), None),
            WatchStep::Measure { moved: true, .. }
        ));
        let stalled = report(&[("done", 2.0), ("total", 10.0)], "downloading", None);
        assert!(matches!(
            moving.tick(
                15 * 60 * 1000 + UpgradeWatch::CEILING_MS + 1,
                Some(stalled),
                None
            ),
            WatchStep::Failed { .. }
        ));
    }
}
