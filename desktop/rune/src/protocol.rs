//! Wire types for the Raven Gateway methods used by this client.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::BTreeMap;

#[derive(Clone, Deserialize)]
pub struct Session {
    pub id: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub preview: String,
    #[serde(default)]
    pub running: bool,
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub updated_at: f64,
    #[serde(default)]
    pub message_count: u64,
    #[serde(default)]
    pub workdir: Option<String>,
    #[serde(default)]
    pub imported: Option<SessionImported>,
}

/// A package read back into the rail: it keeps the file it came from, and it
/// cannot be pinned or archived the way a live conversation can.
#[derive(Clone, Deserialize)]
pub struct SessionImported {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub source_name: String,
}

impl Session {
    pub fn new(id: String, title: &str) -> Self {
        Self {
            id,
            title: title.into(),
            preview: String::new(),
            running: false,
            pinned: false,
            source: String::new(),
            updated_at: 0.0,
            message_count: 0,
            workdir: None,
            imported: None,
        }
    }

    pub fn label(&self) -> String {
        if !self.title.trim().is_empty() {
            self.title.clone()
        } else if !self.preview.trim().is_empty() {
            self.preview.clone()
        } else {
            let tail: String = self
                .id
                .rsplit(':')
                .next()
                .unwrap_or(self.id.as_str())
                .chars()
                .take(15)
                .collect();
            crate::i18n::shared_fill("gui.sess.fallback_title", &[("id", &tail)])
        }
    }

    /// The name an archived row carries: title, then preview, then its id.
    pub fn display_title(&self) -> &str {
        if !self.title.is_empty() {
            &self.title
        } else if !self.preview.is_empty() {
            &self.preview
        } else {
            &self.id
        }
    }

    /// The channel a conversation came from: a scheduled run, a package read
    /// back in, or an ordinary one.
    pub fn origin(&self) -> SessionOrigin {
        if self.source == "cron" {
            SessionOrigin::Cron
        } else if self.source == "imported" || self.imported.is_some() {
            SessionOrigin::Imported
        } else {
            SessionOrigin::Tui
        }
    }
}

/// Where a conversation in the rail came from.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum SessionOrigin {
    Tui,
    Cron,
    Imported,
}

#[derive(Deserialize)]
pub struct SessionList {
    pub sessions: Vec<Session>,
}

#[derive(Clone, Default, Deserialize)]
pub struct SearchHit {
    pub session_id: String,
    #[serde(default)]
    pub text: String,
    /// The position of the message in the list the session resumes with, so
    /// a client can open the conversation at it.
    #[serde(default)]
    pub message_index: Option<usize>,
    /// Who said the message that matched.
    #[serde(default)]
    pub role: Option<String>,
}

#[derive(Deserialize)]
pub struct SessionSearch {
    pub hits: Vec<SearchHit>,
    #[serde(default)]
    pub truncated: bool,
}

#[derive(Deserialize)]
pub struct SessionTitle {
    pub title: Option<String>,
}

#[derive(Deserialize)]
pub struct SessionPinned {
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub session_key: String,
    #[serde(default)]
    pub pending: bool,
}

#[derive(Deserialize)]
pub struct SessionCleared {
    #[serde(default)]
    pub cleared: bool,
}

#[derive(Clone, Default, Deserialize)]
pub struct SessionCompressedSummary {
    #[serde(default)]
    pub headline: String,
    #[serde(default)]
    pub noop: bool,
    #[serde(default)]
    pub note: Option<String>,
}

#[derive(Deserialize)]
pub struct SessionCompressed {
    #[serde(default)]
    pub before_messages: u64,
    #[serde(default)]
    pub after_messages: u64,
    #[serde(default)]
    pub before_tokens: u64,
    #[serde(default)]
    pub after_tokens: u64,
    #[serde(default)]
    pub removed: u64,
    #[serde(default)]
    pub summary: SessionCompressedSummary,
}

#[derive(Deserialize)]
pub struct SessionDelete {
    #[serde(default)]
    pub deleted: Option<String>,
    #[serde(default)]
    pub still_on_disk: bool,
}

#[derive(Deserialize)]
pub struct SessionArchive {
    #[serde(default)]
    pub archived: bool,
    #[serde(default)]
    pub session_key: String,
    #[serde(default)]
    pub pending: bool,
}

/// A forked conversation: the child session the server made, or nothing when
/// the source conversation held no message to fork from.
#[derive(Deserialize)]
pub struct SessionBranch {
    #[serde(default)]
    pub session_id: Option<String>,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub message_count: u64,
}

/// The key one provider saved, read back on request rather than carried
/// along on every read of the provider list.
#[derive(Deserialize)]
pub struct ProviderKeyReply {
    #[serde(default)]
    pub api_key: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct ProviderModels {
    pub slug: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub authenticated: bool,
    #[serde(default)]
    pub has_key: bool,
    #[serde(default)]
    pub is_current: bool,
    #[serde(default)]
    pub api_base: Option<String>,
    #[serde(default)]
    pub default_api_base: Option<String>,
    #[serde(default)]
    pub models: Vec<String>,
    #[serde(default)]
    pub configured_models: Vec<String>,
    #[serde(default = "default_true")]
    pub accepts_api_key: bool,
    #[serde(default)]
    pub needs_api_base: bool,
    #[serde(default)]
    pub auth_type: String,
    #[serde(default)]
    pub key_url: Option<String>,
    #[serde(default)]
    pub homepage: Option<String>,
    #[serde(default)]
    pub gateway: bool,
    #[serde(default)]
    pub route_names: Vec<String>,
    #[serde(default)]
    pub extra_headers: BTreeMap<String, String>,
    #[serde(default)]
    pub protocols: BTreeMap<String, String>,
    #[serde(default)]
    pub protocol_overrides: BTreeMap<String, String>,
    #[serde(default)]
    pub model_labels: BTreeMap<String, ModelLabel>,
    #[serde(default)]
    pub warning: String,
    #[serde(default)]
    pub total_models: u64,
    #[serde(default)]
    pub image_api: bool,
    #[serde(default)]
    pub video_api: bool,
}

fn default_true() -> bool {
    true
}

#[derive(Clone, Default, Deserialize)]
pub struct ModelLabel {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub capabilities: Vec<String>,
    #[serde(default)]
    pub input_modalities: Vec<String>,
    #[serde(default)]
    pub output_modalities: Vec<String>,
    #[serde(default)]
    pub reasoning_efforts: Vec<String>,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub context_window: Option<u64>,
}

#[derive(Clone, Deserialize)]
pub struct ModelOptions {
    pub model: String,
    pub provider: String,
    #[serde(default)]
    pub providers: Vec<ProviderModels>,
    #[serde(default)]
    pub oauth_completed_attempts: BTreeMap<String, String>,
}

#[derive(Clone, Default, Deserialize)]
pub struct SessionModeOption {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
}

#[derive(Default, Deserialize)]
pub struct SessionModeReply {
    #[serde(default)]
    pub mode: Option<String>,
    #[serde(default, rename = "availableModes", alias = "available_modes")]
    pub available_modes: Vec<SessionModeOption>,
}

#[derive(Default, Deserialize)]
pub struct SessionEffortReply {
    #[serde(default)]
    pub effort: Option<String>,
    #[serde(default, rename = "default")]
    pub default_effort: Option<String>,
    #[serde(default)]
    pub options: Vec<String>,
}

#[derive(Clone, Deserialize)]
pub struct DeckTemplateRow {
    pub name: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub size: u64,
    #[serde(default)]
    pub cover: Option<String>,
}

#[derive(Deserialize)]
pub struct DeckTemplatesListReply {
    #[serde(default)]
    pub templates: Vec<DeckTemplateRow>,
    #[serde(default)]
    pub available: bool,
    #[serde(default)]
    pub pending: bool,
}

#[derive(Deserialize)]
pub struct DeckTemplatePagesReply {
    #[serde(default)]
    pub pages: Vec<String>,
}

#[derive(Deserialize)]
pub struct DeckTemplatePickReply {
    pub path: String,
    #[serde(default)]
    pub abs_path: String,
    #[serde(default)]
    pub size: u64,
}

#[derive(Deserialize)]
pub struct InputHistoryList {
    #[serde(default)]
    pub entries: Vec<String>,
}

#[derive(Deserialize)]
pub struct FsUpload {
    pub path: String,
    #[serde(default)]
    pub abs_path: String,
    #[serde(default)]
    pub size: u64,
}

#[derive(Deserialize)]
pub struct SetupStatus {
    #[serde(default)]
    pub provider_configured: bool,
}

#[derive(Deserialize)]
pub struct SettingsSet {
    #[serde(default)]
    pub applied: bool,
    #[serde(default)]
    pub warning: Option<String>,
}

#[derive(Deserialize)]
pub struct ConfigGet {
    #[serde(default)]
    pub config: Map<String, Value>,
}

#[derive(Deserialize)]
pub struct ConfigSet {
    #[serde(default)]
    pub applied: bool,
    #[serde(default)]
    pub needs_restart: bool,
}

#[derive(Deserialize)]
pub struct ModelSaveKey {
    pub provider: ProviderModels,
}

/// One model a provider reports, as the picker draws it.
#[derive(Clone, Default, Deserialize)]
pub struct ModelCandidate {
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub kind: String,
    /// Whether this provider's own list already holds it.
    #[serde(default)]
    pub added: bool,
    /// `live` when the vendor named it just now, `registry` when only the
    /// bundled catalogue does.
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub capabilities: Vec<String>,
    #[serde(default)]
    pub input_modalities: Vec<String>,
    #[serde(default)]
    pub output_modalities: Vec<String>,
    #[serde(default)]
    pub context_window: Option<u64>,
}

/// What a provider says it serves right now, or why it did not answer.
#[derive(Deserialize)]
pub struct ModelFetchModelsReply {
    #[serde(default)]
    pub models: Vec<ModelCandidate>,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub refused: bool,
}

#[derive(Deserialize)]
pub struct OauthLoginReply {
    #[serde(default)]
    pub verification_uri: String,
    #[serde(default)]
    pub user_code: String,
    #[serde(default)]
    pub expires_in: u64,
    #[serde(default)]
    pub attempt_id: Option<String>,
}

/// What a provider's credential check answered, after a connect or a
/// recheck.
#[derive(Clone, Default, Deserialize)]
pub struct ConnectProbe {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub http_status: Option<i64>,
    #[serde(default)]
    pub models_count: Option<u64>,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub refused: bool,
}

#[derive(Clone, Default, Deserialize)]
pub struct ModelCheckKey {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub http_status: Option<i64>,
    #[serde(default)]
    pub models_count: Option<u64>,
    #[serde(default)]
    pub refused: bool,
    pub error: Option<String>,
}

impl ModelCheckKey {
    pub fn probe(&self) -> ConnectProbe {
        ConnectProbe {
            ok: self.ok,
            status: self.status.clone(),
            http_status: self.http_status,
            models_count: self.models_count,
            error: self.error.clone(),
            refused: self.refused,
        }
    }
}

#[derive(Deserialize)]
pub struct ModelDisconnect {
    #[serde(default)]
    pub disconnected: bool,
}

#[derive(Clone, Deserialize)]
pub struct UsageTotals {
    pub calls: u64,
    #[serde(default)]
    pub input_tokens: Option<u64>,
    #[serde(default)]
    pub output_tokens: Option<u64>,
    #[serde(default)]
    pub cache_read_tokens: Option<u64>,
    #[serde(default)]
    pub cost_usd: Option<f64>,
    #[serde(default)]
    pub cost_missing_calls: u64,
}

#[derive(Clone, Deserialize)]
pub struct UsageModel {
    pub model: String,
    pub calls: u64,
    #[serde(default)]
    pub input_tokens: Option<u64>,
    #[serde(default)]
    pub output_tokens: Option<u64>,
    #[serde(default)]
    pub cache_read_tokens: Option<u64>,
    #[serde(default)]
    pub cache_write_tokens: Option<u64>,
    #[serde(default)]
    pub cost_usd: Option<f64>,
}

#[derive(Clone, Deserialize)]
pub struct DailyUsage {
    pub date: String,
    pub calls: u64,
    #[serde(default)]
    pub cost_usd: Option<f64>,
}

#[derive(Clone, Deserialize)]
pub struct ToolCount {
    pub name: String,
    pub count: u64,
}

#[derive(Clone, Deserialize)]
pub struct LlmUsage {
    pub total: UsageTotals,
    #[serde(default)]
    pub models: Vec<UsageModel>,
}

#[derive(Clone, Deserialize)]
pub struct ToolUsage {
    pub total: u64,
    #[serde(default)]
    pub counts: Vec<ToolCount>,
}

#[derive(Clone, Deserialize)]
pub struct Deliverable {
    pub path: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub size: u64,
    #[serde(default)]
    pub media_type: String,
    #[serde(default)]
    pub download_path: String,
    #[serde(default)]
    pub created_at: String,
    #[serde(default)]
    pub missing: bool,
}

#[derive(Deserialize)]
pub struct DeliverablesList {
    #[serde(default)]
    pub files: Vec<Deliverable>,
}

#[derive(Clone, Deserialize)]
pub struct FileChange {
    pub path: String,
    #[serde(default)]
    pub after: String,
    #[serde(default)]
    pub before: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct FileRemoval {
    pub path: String,
    #[serde(default)]
    pub before: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct FileWritten {
    pub path: String,
    #[serde(default)]
    pub created: bool,
    #[serde(default)]
    pub added: Option<u64>,
    #[serde(default)]
    pub removed: Option<u64>,
    #[serde(default)]
    pub diff: Option<String>,
}

#[derive(Clone, Default, Deserialize)]
pub struct BrowserState {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub url: Option<String>,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub started: Option<bool>,
    #[serde(default)]
    pub headful: Option<bool>,
    #[serde(default)]
    pub available: Option<bool>,
    #[serde(default)]
    pub reason: Option<String>,
    #[serde(default)]
    pub loading: Option<bool>,
    #[serde(default)]
    pub can_back: Option<bool>,
    #[serde(default)]
    pub can_forward: Option<bool>,
    #[serde(default)]
    pub tab_count: Option<u64>,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct BrowserTab {
    #[serde(default)]
    pub id: Option<u64>,
    pub index: u64,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub active: bool,
    #[serde(default)]
    pub loading: Option<bool>,
}

impl BrowserTab {
    pub fn web_origin(&self) -> Option<&str> {
        let (scheme, rest) = self.url.split_once("://")?;
        let host = rest.split(['/', '?', '#']).next()?;
        if !matches!(scheme, "https" | "http") || host.is_empty() || host.contains('@') {
            return None;
        }
        Some(&self.url[..scheme.len() + 3 + host.len()])
    }
}

#[derive(Clone, Deserialize)]
pub struct BrowserRef {
    #[serde(rename = "ref")]
    pub reference: String,
    #[serde(default)]
    pub role: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub x: i64,
    #[serde(default)]
    pub y: i64,
    #[serde(default)]
    pub href: Option<String>,
    #[serde(default)]
    pub value: Option<String>,
    #[serde(default)]
    pub disabled: Option<bool>,
}

#[derive(Clone, Deserialize)]
pub struct BrowserConsoleLine {
    #[serde(rename = "type")]
    pub kind: String,
    #[serde(default)]
    pub text: String,
}

#[derive(Deserialize)]
pub struct BrowserTabsReply {
    #[serde(flatten)]
    pub state: BrowserState,
    #[serde(default)]
    pub tabs: Option<Vec<BrowserTab>>,
}

#[derive(Deserialize)]
pub struct BrowserReadReply {
    #[serde(flatten)]
    pub state: BrowserState,
    #[serde(default)]
    pub text: Option<String>,
    #[serde(default)]
    pub refs: Option<Vec<BrowserRef>>,
    #[serde(default)]
    pub console: Option<Vec<BrowserConsoleLine>>,
}

#[derive(Deserialize)]
pub struct BrowserFrameReply {
    #[serde(flatten)]
    pub state: BrowserState,
    #[serde(default)]
    pub jpeg: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct BrowserFramePush {
    #[serde(default)]
    pub url: Option<String>,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub loading: Option<bool>,
    #[serde(default)]
    pub vw: Option<u32>,
    #[serde(default)]
    pub vh: Option<u32>,
    #[serde(default)]
    pub jpeg: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct ChannelField {
    pub key: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub required: bool,
    #[serde(default)]
    pub secret: bool,
    #[serde(default)]
    pub set: bool,
}

#[derive(Clone, Deserialize)]
pub struct ChannelRow {
    pub name: String,
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub configured: bool,
    #[serde(default)]
    pub missing: Vec<String>,
    #[serde(default)]
    pub fields: Vec<ChannelField>,
    #[serde(default)]
    pub running: Option<bool>,
    #[serde(default)]
    pub connected: Option<bool>,
    #[serde(default)]
    pub qr_login: Option<bool>,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub cannot_start: bool,
    #[serde(default)]
    pub cannot_start_reason: Option<String>,
}

#[derive(Deserialize)]
pub struct ChannelsStatus {
    #[serde(default)]
    pub channels: Vec<ChannelRow>,
    #[serde(default)]
    pub gateway_running: bool,
}

/// The pending sign-in code for one channel, read off the live adapter.
#[derive(Deserialize)]
pub struct ChannelsQrReply {
    #[serde(default)]
    pub qr: Option<String>,
    #[serde(default)]
    pub qr_text: Option<String>,
    #[serde(default)]
    pub connected: bool,
    #[serde(default)]
    pub running: bool,
}

#[derive(Deserialize)]
pub struct ChannelsConfigure {
    #[serde(default)]
    pub applied: bool,
    #[serde(default)]
    pub outcome: Option<String>,
    #[serde(default)]
    pub detail: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct ImportPlatform {
    pub platform: String,
    #[serde(default)]
    pub scannable: bool,
    #[serde(default)]
    pub memory_files: u64,
    #[serde(default)]
    pub conversations: u64,
    #[serde(default)]
    pub estimated_size: u64,
    #[serde(default)]
    pub skills: u64,
}

#[derive(Deserialize)]
pub struct ImportScan {
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub platforms: Vec<ImportPlatform>,
}

#[derive(Clone, Default, Deserialize)]
pub struct ImportPlatformProgress {
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub submitted: u64,
    #[serde(default)]
    pub failed: u64,
}

#[derive(Clone, Deserialize)]
pub struct ImportStatus {
    #[serde(default)]
    pub running: bool,
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub submitted: u64,
    #[serde(default)]
    pub failed: u64,
    #[serde(default)]
    pub by_platform: std::collections::BTreeMap<String, ImportPlatformProgress>,
    #[serde(default)]
    pub phase: Option<ImportPhase>,
    #[serde(default)]
    pub current: Option<ImportCurrent>,
    #[serde(default)]
    pub phases: Option<ImportPhases>,
    #[serde(default)]
    pub tier: Option<String>,
    #[serde(default)]
    pub platforms: Vec<String>,
}

/// The phase a run is in while it writes what came back.
#[derive(Clone, Default, Deserialize)]
pub struct ImportPhase {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub current: u64,
    #[serde(default)]
    pub total: u64,
}

/// The source a pass is on, and how far into it the pass has come.
#[derive(Clone, Default, Deserialize)]
pub struct ImportCurrent {
    #[serde(default)]
    pub platform: String,
    #[serde(default)]
    pub sent: u64,
    #[serde(default)]
    pub total: u64,
}

/// The verdict on the phases behind a run.
#[derive(Clone, Default, Deserialize)]
pub struct ImportPhases {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub errors: Vec<String>,
}

#[derive(Deserialize)]
pub struct ImportRun {
    #[serde(default)]
    pub started: bool,
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub detail: String,
}

#[derive(Deserialize)]
pub struct ImportStop {
    #[serde(default)]
    pub stopped: bool,
}

#[derive(Deserialize)]
pub struct SessionExport {
    #[serde(default)]
    pub exported: bool,
    #[serde(default)]
    pub path: Option<String>,
    #[serde(default)]
    pub reason: Option<String>,
    #[serde(default)]
    pub candidates: Vec<String>,
}

#[derive(Clone, Default, Deserialize)]
#[serde(default)]
pub struct ClarifyQuestion {
    pub question: String,
    pub choices: Option<Vec<String>>,
    pub header: String,
    pub recommended: String,
    pub multi_select: bool,
}

impl ClarifyQuestion {
    pub fn choices(&self) -> &[String] {
        self.choices.as_deref().unwrap_or_default()
    }
}

#[derive(Clone, Deserialize)]
pub struct ClarifyRequest {
    #[serde(default)]
    pub conversation_id: String,
    pub request_id: String,
    #[serde(flatten)]
    pub current: ClarifyQuestion,
    #[serde(default)]
    pub index: usize,
    #[serde(default)]
    pub total: usize,
    #[serde(default, deserialize_with = "clarify_batch")]
    pub batch: Vec<ClarifyQuestion>,
}

// An incomplete batch must not cost the gateway its current question.
// Keep each position, including entries the reader has already answered.
fn clarify_batch<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Vec<ClarifyQuestion>, D::Error> {
    Ok(match Value::deserialize(d)? {
        Value::Array(entries) => entries
            .into_iter()
            .map(|entry| serde_json::from_value(entry).unwrap_or_default())
            .collect(),
        _ => Vec::new(),
    })
}

fn null_as_empty_string<'de, D: serde::Deserializer<'de>>(d: D) -> Result<String, D::Error> {
    Ok(Option::<String>::deserialize(d)?.unwrap_or_default())
}

#[derive(Deserialize)]
pub struct ClarifyClosed {
    pub conversation_id: String,
    pub request_id: String,
}

#[derive(Clone, Deserialize)]
pub struct CredentialRequest {
    pub request_id: String,
    pub conversation_id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub replaces: bool,
}

/// A folder chosen in the host's own folder dialog: the path, and
/// whether the host would let a conversation run there.
#[derive(Deserialize)]
pub struct FsPickDirReply {
    #[serde(default)]
    pub path: String,
    pub ok: bool,
}

/// The host's answer to a file it was asked to open or show.
#[derive(Deserialize)]
pub struct FsOkReply {
    #[serde(default)]
    pub ok: bool,
}

/// What a package import left behind: the session it made, or the one
/// that was already there.
#[derive(Deserialize)]
pub struct ImportedUploadReply {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub session_key: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub source_name: String,
    #[serde(default)]
    pub imported_at: String,
}

/// The credential cards still open on the host, for a session that was
/// reopened: the turn is still stopped on them.
#[derive(Deserialize)]
pub struct CredentialPendingReply {
    #[serde(default)]
    pub requests: Vec<CredentialRequest>,
}

#[derive(Deserialize)]
pub struct CredentialClosed {
    pub request_id: String,
    pub conversation_id: String,
    #[serde(default)]
    pub reason: String,
}

#[derive(Clone, Deserialize)]
pub struct ConfirmRequest {
    pub request_id: String,
    #[serde(default)]
    pub prompt: String,
    #[serde(default)]
    pub default: bool,
    #[serde(default)]
    pub conversation_id: Option<String>,
}

#[derive(Deserialize)]
pub struct AskResult {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct TrajectoryTurn {
    pub trace_id: String,
    #[serde(default)]
    pub number: u64,
    #[serde(default)]
    pub in_progress: bool,
    #[serde(default)]
    pub start: String,
    #[serde(default)]
    pub input_preview: String,
    #[serde(default)]
    pub stopped_by: Option<String>,
    #[serde(default)]
    pub failure: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct BugReportProbe {
    #[serde(default)]
    pub reachable: bool,
    #[serde(default)]
    pub target: String,
    #[serde(default)]
    pub reason: String,
}

#[derive(Clone, Default, Serialize, Deserialize)]
pub struct BugReportProblem {
    pub description: String,
    #[serde(default)]
    pub expected: String,
    #[serde(default)]
    pub actual: String,
    #[serde(default)]
    pub severity: String,
    #[serde(default)]
    pub steps: String,
    #[serde(default)]
    pub reporter: String,
}

#[derive(Deserialize)]
pub struct BugReportStart {
    pub report_id: String,
}

#[derive(Clone, Default, Deserialize)]
pub struct BugReportFailure {
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub retryable: bool,
    #[serde(default)]
    pub status: Option<i64>,
}

#[derive(Clone, Default, Deserialize)]
pub struct BugReportHistory {
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub auto_kept: u64,
    #[serde(default)]
    pub auto_redacted: u64,
    #[serde(default)]
    pub warning: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct BugReportSource {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub count: u64,
}

#[derive(Clone, Deserialize)]
pub struct BugReportItem {
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub value: String,
    #[serde(default)]
    pub masked_sample: String,
    #[serde(default)]
    pub count: u64,
    #[serde(default)]
    pub sources: Vec<BugReportSource>,
    #[serde(default)]
    pub linked: Vec<String>,
    #[serde(default)]
    pub hint: Option<String>,
}

#[derive(Clone, Default, Deserialize)]
pub struct BugReportSummary {
    #[serde(default)]
    pub classification: String,
    #[serde(default)]
    pub warnings: Vec<String>,
    #[serde(default)]
    pub size_bytes: Option<u64>,
    #[serde(default)]
    pub auto_replaced: u64,
    #[serde(default)]
    pub kept: u64,
    #[serde(default)]
    pub redacted: u64,
    #[serde(default)]
    pub acknowledged: u64,
    #[serde(default)]
    pub completeness: String,
}

#[derive(Clone, Deserialize)]
pub struct BugReportReceipt {
    pub receipt_id: String,
    #[serde(default)]
    pub duplicate: bool,
}

#[derive(Clone, Deserialize)]
pub struct BugReportStatus {
    pub report_id: String,
    #[serde(default)]
    pub bug_report_id: Option<String>,
    #[serde(default)]
    pub phase: String,
    #[serde(default)]
    pub error: Option<BugReportFailure>,
    #[serde(default)]
    pub history: Option<BugReportHistory>,
    #[serde(default)]
    pub items: Option<Vec<BugReportItem>>,
    #[serde(default)]
    pub summary: Option<BugReportSummary>,
    #[serde(default)]
    pub receipt: Option<BugReportReceipt>,
    #[serde(default)]
    pub record_dir: Option<String>,
}

#[derive(Clone, Serialize)]
pub struct BugReportDecision {
    pub item_id: String,
    pub action: String,
}

#[derive(Clone, Deserialize)]
pub struct BugReportContextGroup {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub spans: Vec<Vec<i64>>,
    #[serde(default)]
    pub count: u64,
}

#[derive(Clone, Deserialize)]
pub struct BugReportItemResult {
    #[serde(default)]
    pub groups: Vec<BugReportContextGroup>,
    #[serde(default)]
    pub total_groups: u64,
}

#[derive(Deserialize)]
pub struct BugReportOk {
    #[serde(default)]
    pub ok: bool,
}

#[derive(Deserialize)]
pub struct TrajectoryTurns {
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub turns: Vec<TrajectoryTurn>,
}

#[derive(Deserialize)]
pub struct TrajectoryExportJob {
    pub job_id: String,
}

#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryExportCounts {
    #[serde(default)]
    pub spans: u64,
    #[serde(default)]
    pub artifacts: u64,
    #[serde(default)]
    pub messages: u64,
}

#[derive(Clone, Deserialize)]
pub struct TrajectoryExportStatus {
    pub job_id: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub phase: String,
    #[serde(default)]
    pub file_name: String,
    #[serde(default)]
    pub download_url: Option<String>,
    #[serde(default)]
    pub size_bytes: Option<u64>,
    #[serde(default)]
    pub counts: Option<TrajectoryExportCounts>,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
pub struct TrajectoryEntry {
    pub entry_id: String,
    #[serde(default)]
    pub revision: u64,
    /// The tuple the index orders by. A change feed carries the key on every
    /// entry, so a reader places an entry where the index would.
    #[serde(default)]
    pub sort_key: Vec<Value>,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub span_name: String,
    #[serde(default)]
    pub slot: String,
    #[serde(default)]
    pub trace_id: String,
    #[serde(default)]
    pub span_id: String,
    #[serde(default)]
    pub parent_span_id: Option<String>,
    #[serde(default)]
    pub turn_span_id: Option<String>,
    #[serde(default)]
    pub turn_number: Option<u64>,
    #[serde(default)]
    pub turn_start: bool,
    #[serde(default)]
    pub subagent_scope: Option<String>,
    #[serde(default)]
    pub opens_subagent_scope: Option<String>,
    #[serde(default)]
    pub dispatched_by_subagent_scope: Option<String>,
    #[serde(default)]
    pub origin: String,
    #[serde(default)]
    pub event_time: String,
    #[serde(default)]
    pub preview: Option<String>,
    #[serde(default)]
    pub operation_status: String,
    #[serde(default)]
    pub operation_start: Option<String>,
    #[serde(default)]
    pub operation_end: Option<String>,
    #[serde(default)]
    pub status_evidence: Vec<String>,
    #[serde(default)]
    pub failure_entry: bool,
    #[serde(default)]
    pub integrity: Vec<String>,
    #[serde(default)]
    pub meta: Map<String, Value>,
}

#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryIndexState {
    #[serde(default)]
    pub phase: String,
    #[serde(default)]
    pub scanned_bytes: u64,
    #[serde(default)]
    pub total_bytes: u64,
    #[serde(default)]
    pub head_truncated: u64,
    #[serde(default)]
    pub recovering_traces: u64,
    #[serde(default)]
    pub unresolved_traces: u64,
    #[serde(default)]
    pub unresolved_dropped: u64,
    #[serde(default)]
    pub oversized_lines_dropped: u64,
    #[serde(default)]
    pub preview_pending: u64,
    #[serde(default)]
    pub failure: Option<String>,
}

#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryList {
    /// The version of the index the snapshot answers for. A change feed is
    /// asked against it.
    #[serde(default)]
    pub epoch: String,
    /// The revision the snapshot ends at: the watermark the feed starts from.
    #[serde(default)]
    pub snapshot_revision: u64,
    #[serde(default)]
    pub entries: Vec<TrajectoryEntry>,
    #[serde(default)]
    pub next_cursor: Option<String>,
    #[serde(default)]
    pub index_state: TrajectoryIndexState,
    #[serde(default)]
    pub complete: bool,
}

/// One entry the index no longer has.
#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryRemoved {
    #[serde(default)]
    pub entry_id: String,
    #[serde(default)]
    pub revision: u64,
    #[serde(default)]
    pub replaced_by: Option<String>,
}

/// What the trajectory changed by since the last read.
#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryChangesReply {
    #[serde(default)]
    pub epoch: String,
    #[serde(default)]
    pub from_revision: u64,
    #[serde(default)]
    pub to_revision: u64,
    #[serde(default)]
    pub upserts: Vec<TrajectoryEntry>,
    #[serde(default)]
    pub removed: Vec<TrajectoryRemoved>,
    #[serde(default)]
    pub has_more: bool,
    #[serde(default)]
    pub reset_required: bool,
    #[serde(default)]
    pub index_state: TrajectoryIndexState,
}

#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryState {
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub recording_enabled: bool,
}

#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryBlockDescriptor {
    pub id: String,
    #[serde(default)]
    pub renderer: String,
    #[serde(default)]
    pub availability: String,
    #[serde(default)]
    pub preview: Option<Value>,
    #[serde(default)]
    pub total_items: Option<u64>,
    #[serde(default)]
    pub related_operation: Option<String>,
    #[serde(default)]
    pub reason: Option<String>,
}

/// One block of a trajectory entry, read in full.
#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryBlockReply {
    #[serde(default)]
    pub entry_id: String,
    #[serde(default)]
    pub entry_revision: u64,
    #[serde(default)]
    pub epoch: String,
    #[serde(default)]
    pub block_id: String,
    #[serde(default)]
    pub renderer: String,
    #[serde(default)]
    pub availability: String,
    #[serde(default)]
    pub reason: Option<String>,
    #[serde(default)]
    pub data: Option<Value>,
    #[serde(default)]
    pub next_cursor: Option<String>,
    #[serde(default)]
    pub total_items: Option<u64>,
    #[serde(default)]
    pub integrity: Vec<String>,
    #[serde(default)]
    pub truncated: bool,
}

#[derive(Clone, Default, Deserialize)]
pub struct TrajectoryDetail {
    #[serde(default)]
    pub session_key: String,
    pub entry_id: String,
    #[serde(default)]
    pub entry_revision: u64,
    /// The version of the entry this detail answers for. A block is read
    /// against it, so a block never belongs to another version.
    #[serde(default)]
    pub epoch: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub span_name: String,
    #[serde(default)]
    pub slot: String,
    #[serde(default)]
    pub operation_status: String,
    #[serde(default)]
    pub status_evidence: Vec<String>,
    #[serde(default)]
    pub failure_entry: bool,
    #[serde(default)]
    pub integrity: Vec<String>,
    #[serde(default)]
    pub notes: Vec<String>,
    #[serde(default)]
    pub blocks: Vec<TrajectoryBlockDescriptor>,
    #[serde(default)]
    pub revision_changed: bool,
    #[serde(default)]
    pub truncated: bool,
}

/// What fixes a refusal, as the server classified it: which kind of fix, and
/// the command that makes it on this machine when one is known.
#[derive(Clone, Debug, Default, Deserialize)]
pub struct Remedy {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub command: String,
    #[serde(default)]
    pub then: String,
    #[serde(default)]
    pub needs: String,
    #[serde(default)]
    pub found: String,
}

impl Remedy {
    /// The known fix kind, with a runtime verdict missing its versions read as
    /// a launch that quit, or `None` for a kind this client does not know.
    pub fn known_kind(&self) -> Option<&'static str> {
        let kind = if self.kind == "runtime" && (self.needs.is_empty() || self.found.is_empty()) {
            "exited"
        } else {
            self.kind.as_str()
        };
        Some(match kind {
            "sign_in" => "sign_in",
            "setup" => "setup",
            "api_key" => "api_key",
            "download" => "download",
            "model" => "model",
            "billing" => "billing",
            "quota" => "quota",
            "network" => "network",
            "silent" => "silent",
            "upgrade" => "upgrade",
            "exited" => "exited",
            "runtime" => "runtime",
            "plan" => "plan",
            "config" => "config",
            _ => return None,
        })
    }
}

#[derive(Clone, Deserialize)]
pub struct ExtAgentRow {
    pub name: String,
    #[serde(default)]
    pub preset: Option<String>,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub configured: bool,
    #[serde(default)]
    pub builtin: bool,
    #[serde(default)]
    pub vendored: bool,
    #[serde(default)]
    pub own: bool,
    #[serde(default)]
    pub machine: Option<String>,
    #[serde(default)]
    pub probe_status: String,
    #[serde(default)]
    pub probe_detail: String,
    #[serde(default)]
    pub group: String,
    #[serde(default)]
    pub has_api_key: bool,
    /// Whether this agent keeps a conversation, so a reader can be given an
    /// instance of it.
    #[serde(default)]
    pub stateful: bool,
    #[serde(default)]
    pub test_running: bool,
    #[serde(default)]
    pub building: bool,
    /// How this agent can be installed here, and the install in flight.
    #[serde(default)]
    pub installation: Option<AgentInstallation>,
    /// The model this agent runs on, when one was picked.
    #[serde(default)]
    pub model: Option<String>,
    /// The models this agent may run on, as its own menu names them.
    #[serde(default)]
    pub model_choices: Vec<ModelChoice>,
    #[serde(default)]
    pub effort_choices: Vec<ModelChoice>,
    #[serde(default)]
    pub effort: Option<String>,
    #[serde(default)]
    pub needs_auth: bool,
    #[serde(default)]
    pub last_test_ok: Option<bool>,
    #[serde(default)]
    pub last_test_detail: Option<String>,
    /// When the last remembered test ran, in milliseconds since the epoch.
    #[serde(default)]
    pub last_test_at_ms: Option<u64>,
    /// The fix the server named for the last failed test, when it knew one.
    #[serde(default)]
    pub last_test_remedy: Option<Remedy>,
    #[serde(default)]
    pub upgrade_to: Option<String>,
    /// What a write of a model may set on this row: the agent's own menu, the
    /// host's catalogue, or nothing at all.
    #[serde(default)]
    pub model_source: String,
    /// The executable the probe looked for and did not find, on a missing row.
    #[serde(default)]
    pub probe_missing: Option<String>,
    /// The routes this row offers to other agents.
    #[serde(default)]
    pub routes: Vec<AgentRoute>,
}

/// One route a row offers to another agent, with the readiness the server's
/// router applies.
#[derive(Clone, Deserialize, Default)]
pub struct AgentRoute {
    #[serde(default)]
    pub to: String,
    #[serde(default)]
    pub image_search_ready: Option<bool>,
}

/// One model an agent can run on, as the menu that offers it names it.
#[derive(Clone, Deserialize)]
pub struct ModelChoice {
    pub value: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub group: String,
}

/// What the installer says about one agent: whether this computer may
/// install it, and how the last install ended.
#[derive(Clone, Deserialize)]
pub struct AgentInstallation {
    #[serde(default)]
    pub availability: String,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub method: Option<String>,
    /// Whether the install is already in place, when the installer knows.
    #[serde(default)]
    pub prepared: Option<bool>,
    #[serde(default)]
    pub candidate_version: Option<String>,
    #[serde(default)]
    pub operation: Option<AgentInstallOperation>,
}

/// What the installer answers when it takes a request: whether it
/// started, and what it says about the agent's install.
#[derive(Clone, Deserialize)]
pub struct AgentInstallReply {
    #[serde(default)]
    pub started: bool,
    #[serde(default)]
    pub installation: Option<AgentInstallation>,
}

/// One install, as the row reports it while it runs and after it ends.
#[derive(Clone, Default, Deserialize)]
pub struct AgentInstallOperation {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub phase: String,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub error_code: Option<String>,
    #[serde(default)]
    pub retryable: bool,
    #[serde(default)]
    pub started_at_ms: u64,
    #[serde(default)]
    pub finished_at_ms: Option<u64>,
}

#[derive(Deserialize)]
pub struct ExtAgentRows {
    #[serde(default)]
    pub rows: Vec<ExtAgentRow>,
}

/// One preset a machine's node can start, as `subagents.presets` lists it:
/// what it is, and where an entry of it already runs.
#[derive(Clone, Deserialize)]
pub struct PresetChoice {
    pub preset: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub description: String,
    /// Whether an entry of this preset runs on this computer.
    #[serde(default)]
    pub connected_here: bool,
    /// The machines a connected entry of this preset runs on.
    #[serde(default)]
    pub on_machines: Vec<String>,
    /// The machines where an entry of it exists but is switched off, with
    /// that entry's name: it still holds the machine for the add.
    #[serde(default)]
    pub off_on_machines: Vec<PresetOffEntry>,
}

/// One switched-off entry of a preset, with the machine it holds.
#[derive(Clone, Deserialize)]
pub struct PresetOffEntry {
    #[serde(default)]
    pub machine: String,
    #[serde(default)]
    pub name: String,
}

/// The presets a machine can start, as `subagents.presets` answers them.
#[derive(Deserialize)]
pub struct SubagentPresetsReply {
    #[serde(default)]
    pub presets: Vec<PresetChoice>,
}

/// One registered machine, as `machines.list` answers it: what the
/// machine is and how this computer's link to it is doing. The way onto it
/// never travels here -- the server hands over no address, account or key.
#[derive(Clone, Deserialize)]
pub struct MachineRow {
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub transport: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub agents: u64,
    #[serde(default)]
    pub node_version: Option<String>,
    #[serde(default)]
    pub node_current: bool,
    #[serde(default)]
    pub auth: Option<String>,
    #[serde(default)]
    pub install: Option<MachineInstall>,
    #[serde(default)]
    pub paths: Vec<String>,
    #[serde(default)]
    pub problems: Vec<String>,
    /// The agent entries that run on this machine, by name.
    #[serde(default)]
    pub agents_here: Vec<String>,
    /// The entries on this machine that are switched off, by name.
    #[serde(default)]
    pub agents_off_here: Vec<String>,
}

/// The last node install asked for from the page: in flight, or how it ended.
#[derive(Clone, Deserialize)]
pub struct MachineInstall {
    #[serde(default)]
    pub running: bool,
    #[serde(default)]
    pub ok: Option<bool>,
    #[serde(default)]
    pub detail: String,
}

#[derive(Deserialize)]
pub struct MachineRows {
    #[serde(default)]
    pub rows: Vec<MachineRow>,
}

/// What the registry's doctor says about one machine, or about the registry
/// file itself when the row is empty.
#[derive(Clone, Deserialize)]
pub struct MachineProblem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub blocking: bool,
    #[serde(default)]
    pub detail: String,
}

#[derive(Deserialize)]
pub struct MachineProblems {
    #[serde(default)]
    pub problems: Vec<MachineProblem>,
}

/// The private keys on this computer, as the register form proposes them:
/// ssh's own default identities first.
#[derive(Deserialize)]
pub struct MachinesLocalKeysReply {
    #[serde(default)]
    pub keys: Vec<String>,
}

/// What `machines.add` answers: whether the machine was written, the
/// server's own sentence, and the kind of refusal when it was not.
#[derive(Clone, Deserialize)]
pub struct MachineAdded {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub reason: String,
    /// The row the server wrote, when it wrote one.
    #[serde(default)]
    pub row: Option<MachineRow>,
}

#[derive(Clone, Deserialize)]
pub struct MachineInstallStarted {
    #[serde(default)]
    pub started: bool,
    #[serde(default)]
    pub detail: String,
}

#[derive(Clone, Deserialize)]
pub struct MachineRemoved {
    #[serde(default)]
    pub removed: bool,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub agents: Vec<String>,
}

/// What one write on an agent answers: the flag the server set, or the name
/// it wrote. A write of a description carries neither.
#[derive(Clone, Deserialize)]
pub struct AgentWrite {
    #[serde(default)]
    pub added: bool,
    #[serde(default)]
    pub updated: bool,
    #[serde(default)]
    pub enabled: Option<bool>,
    #[serde(default)]
    pub removed: Option<bool>,
    #[serde(default)]
    pub name: String,
}

#[derive(Deserialize)]
pub struct AgentMenu {
    pub ok: bool,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub models: Vec<ModelChoice>,
    #[serde(default)]
    pub effort_choices: Vec<ModelChoice>,
}

#[derive(Deserialize)]
pub struct AgentBuild {
    pub building: bool,
    #[serde(default)]
    pub detail: String,
}

/// The verdict of a test: did the agent answer, or did the run stop early.
#[derive(Clone, Deserialize)]
pub struct AgentTest {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub cancelled: bool,
}

#[derive(Clone, Default, Deserialize)]
pub struct SubagentMessage {
    #[serde(default)]
    pub role: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub tool_call_id: String,
    #[serde(default)]
    pub reasoning_content: String,
    #[serde(default)]
    pub tool_calls: Vec<SubagentToolCall>,
}

#[derive(Clone, Default, Deserialize)]
#[serde(default)]
pub struct Delegation {
    pub id: String,
    pub kind: String,
    pub run_id: Option<String>,
    pub node: Option<String>,
    pub status: String,
    pub label: String,
    pub agent: Option<String>,
    pub instance: Option<String>,
    pub started_at: Option<String>,
    pub ended_at: Option<String>,
}

#[derive(Deserialize)]
pub struct DelegationList {
    #[serde(default)]
    pub items: Vec<Delegation>,
}

#[derive(Clone, Default, Deserialize)]
pub struct SubagentToolCall {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub arguments: String,
}

#[derive(Clone, Deserialize)]
pub struct SubagentContext {
    pub id: String,
    #[serde(default, deserialize_with = "null_as_empty_string")]
    pub label: String,
    #[serde(default, deserialize_with = "null_as_empty_string")]
    pub status: String,
    #[serde(default, deserialize_with = "null_as_empty_string")]
    pub agent: String,
    #[serde(default)]
    pub tokens: Option<u64>,
    #[serde(default)]
    pub tokens_in: Option<u64>,
    #[serde(default)]
    pub tokens_out: Option<u64>,
    #[serde(default)]
    pub tool_calls: Vec<String>,
    #[serde(default)]
    pub messages: Vec<SubagentMessage>,
}

/// One sub-agent instance a session used: the handle a direct chat is
/// addressed to, the agent behind it, and what it was last doing.
#[derive(Clone, Deserialize)]
pub struct InstanceRow {
    pub agent: String,
    pub handle: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub status: String,
    /// What this instance was asked, in one line.
    #[serde(default)]
    pub title: Option<String>,
    /// What the graph this instance belongs to was dispatched for. Absent for
    /// an instance that came from no orchestration.
    #[serde(default, rename = "runTitle")]
    pub run_title: Option<String>,
    /// Whether a conversation can be opened with this row.
    #[serde(default)]
    pub resumable: bool,
    #[serde(default, rename = "updatedAtMs")]
    pub updated_at_ms: Option<u64>,
    #[serde(default, rename = "createdAtMs")]
    pub created_at_ms: Option<u64>,
    #[serde(default, rename = "runId")]
    pub run_id: Option<String>,
    /// When the turn this instance is answering right now began. Absent when
    /// it is answering none, so presence is what says it is working.
    #[serde(default, rename = "turnStartedAtMs")]
    pub turn_started_at_ms: Option<u64>,
    #[serde(default, rename = "nodeId")]
    pub node_id: Option<String>,
}

/// The instances a session has used, and how many direct-chat entries it
/// still owes its main agent.
#[derive(Deserialize)]
pub struct SubagentInstancesReply {
    #[serde(default)]
    pub instances: Vec<InstanceRow>,
    #[serde(default)]
    pub pending_handoff_count: usize,
}

/// One turn of one instance's own conversation.
#[derive(Clone, Deserialize)]
pub struct DirectTurn {
    #[serde(default)]
    pub call_id: String,
    #[serde(default)]
    pub role: String,
    #[serde(default)]
    pub content: String,
    #[serde(default)]
    pub at_ms: Option<u64>,
    /// The thought that preceded this turn, where the transport reports one.
    #[serde(default)]
    pub reasoning_content: Option<String>,
    /// The call this turn answers, on a tool row.
    #[serde(default)]
    pub tool_call_id: Option<String>,
    /// The calls this turn made on the way.
    #[serde(default)]
    pub tool_calls: Vec<InstanceToolCall>,
    /// Set on a row from a turn still running.
    #[serde(default)]
    pub live: bool,
    /// Set on a question that was merged into a turn already running.
    #[serde(default)]
    pub steer: bool,
    /// Set on a trailing question whose turn died with its session.
    #[serde(default)]
    pub interrupted: bool,
}

/// One call one instance made on the way.
#[derive(Clone, Deserialize)]
pub struct InstanceToolCall {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub arguments: String,
}

/// One rung an agent advertises, as its own handshake reported it.
#[derive(Clone, Deserialize)]
pub struct SubagentModeOption {
    pub id: String,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
}

/// One instance's mode override, and the rungs it may take.
#[derive(Clone, Default, Deserialize)]
pub struct SubagentInstanceModeReply {
    /// This instance's own override, when it has one.
    #[serde(default)]
    pub mode: Option<String>,
    /// What a dispatch runs at when there is no override.
    #[serde(default)]
    pub inherited: Option<String>,
    #[serde(default, rename = "availableModes", alias = "available_modes")]
    pub available_modes: Vec<SubagentModeOption>,
}

/// One instance's model override, and the models it may take.
#[derive(Clone, Default, Deserialize)]
pub struct SubagentInstanceModelReply {
    /// This instance's own override, when it has one.
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default, rename = "availableModels", alias = "available_models")]
    pub available_models: Vec<ModelChoice>,
}

/// The instance a create answers with.
#[derive(Deserialize)]
pub struct SubagentInstanceCreateReply {
    pub instance: InstanceRow,
}

/// One instance's whole conversation.
#[derive(Deserialize)]
pub struct SubagentInstanceTurnsReply {
    #[serde(default)]
    pub turns: Vec<DirectTurn>,
}

/// What a forget answers: whether the row was there to drop.
#[derive(Deserialize)]
pub struct SubagentInstanceForgetReply {
    #[serde(default)]
    pub removed: bool,
}

#[derive(Clone, Deserialize)]
pub struct KnowledgeStatus {
    #[serde(default)]
    pub extensions: Vec<String>,
    #[serde(default)]
    pub configured: bool,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub provider: String,
}

fn default_top_k() -> u64 {
    6
}
fn default_piece_size() -> u64 {
    2048
}
fn default_context_size() -> u64 {
    64
}
fn default_separator() -> String {
    "\n\n".into()
}

#[derive(Clone, Deserialize)]
pub struct KnowledgeBase {
    #[serde(default = "default_true")]
    pub smart_chunking: bool,
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub starred: bool,
    #[serde(default)]
    pub created_at: String,
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub documents: u64,
    #[serde(default)]
    pub chunks: u64,
    #[serde(default)]
    pub embedding_model: String,
    #[serde(default)]
    pub embedding_provider: String,
    #[serde(default = "default_top_k")]
    pub top_k: u64,
    #[serde(default = "default_separator")]
    pub separator: String,
    #[serde(default = "default_piece_size")]
    pub chunk_size: u64,
    #[serde(default)]
    pub chunk_overlap: u64,
    #[serde(default = "default_context_size")]
    pub table_context_size: u64,
    #[serde(default = "default_context_size")]
    pub image_context_size: u64,
}

#[derive(Clone, Deserialize)]
pub struct KnowledgeDocument {
    #[serde(default)]
    pub updated_at: String,
    pub id: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub media_type: String,
    #[serde(default)]
    pub size: u64,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub chunk_count: u64,
    #[serde(default)]
    pub error: String,
    #[serde(default)]
    pub warning: String,
    #[serde(default)]
    pub folder_id: String,
}

#[derive(Clone, Deserialize)]
pub struct KnowledgeFolder {
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub documents: u64,
}

#[derive(Clone, Deserialize)]
pub struct KnowledgeHit {
    #[serde(default)]
    pub chunk_index: usize,
    #[serde(default)]
    pub score: f64,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub document_id: String,
    #[serde(default)]
    pub retrieval: String,
}

#[derive(Deserialize)]
pub struct KnowledgeBases {
    #[serde(default)]
    pub bases: Vec<KnowledgeBase>,
}

/// The bases a session may search, as the gateway answers after a change.
#[derive(Deserialize)]
pub struct SessionKnowledge {
    #[serde(default)]
    pub knowledge_bases: Vec<String>,
}

#[derive(Deserialize)]
pub struct KnowledgeDocumentReply {
    pub document: KnowledgeDocument,
}

#[derive(Deserialize)]
pub struct KnowledgeDocuments {
    #[serde(default)]
    pub documents: Vec<KnowledgeDocument>,
}

/// One indexed piece of a document, as the page reads it.
#[derive(Clone, Deserialize)]
pub struct KnowledgeRegion {
    pub page_number: u32,
    pub x0: f64,
    pub top: f64,
    pub x1: f64,
    pub bottom: f64,
}

#[derive(Clone, Deserialize)]
pub struct KnowledgeChunk {
    #[serde(default)]
    pub regions: Vec<KnowledgeRegion>,
    #[serde(default)]
    pub chunk_index: usize,
    #[serde(default)]
    pub total_chunks: usize,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub layout_type: String,
    #[serde(default)]
    pub page_number: Option<u32>,
    #[serde(default)]
    pub page_end: Option<u32>,
    #[serde(default)]
    pub heading_path: Vec<String>,
    #[serde(default)]
    pub chunk_id: String,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default)]
    pub manual: bool,
    #[serde(default)]
    pub has_crop: bool,
}

#[derive(Deserialize)]
pub struct KnowledgeChunksReply {
    #[serde(default)]
    pub chunks: Vec<KnowledgeChunk>,
    #[serde(default)]
    pub total: usize,
}

#[derive(Deserialize)]
pub struct KnowledgeBaseReply {
    pub base: KnowledgeBase,
}

#[derive(Deserialize)]
pub struct KnowledgeFolders {
    #[serde(default)]
    pub folders: Vec<KnowledgeFolder>,
}

#[derive(Deserialize)]
pub struct KnowledgeFolderReply {
    pub folder: KnowledgeFolder,
}

#[derive(Deserialize)]
pub struct KnowledgeSearch {
    #[serde(default)]
    pub hits: Vec<KnowledgeHit>,
}

#[derive(Clone, Deserialize)]
pub struct MemoryStats {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub backend: Option<String>,
    #[serde(default)]
    pub episodes: u64,
    #[serde(default)]
    pub profiles: u64,
    #[serde(default)]
    pub agent_cases: u64,
    #[serde(default)]
    pub agent_skills: u64,
    #[serde(default)]
    pub note: Option<String>,
    #[serde(default)]
    pub available_backends: Vec<String>,
    #[serde(default)]
    pub local_running: bool,
    #[serde(default = "default_true")]
    pub local_startable: bool,
    #[serde(default)]
    pub cloud_key_set: bool,
    #[serde(default)]
    pub everme_status: Option<String>,
}

#[derive(Clone, Default, Deserialize)]
pub struct MemorySwitchStatus {
    #[serde(default)]
    pub active: bool,
}

#[derive(Clone, Deserialize)]
pub struct MemoryLocalStart {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub detail: Option<String>,
    #[serde(default)]
    pub state: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct MemoryCloudProbe {
    #[serde(default)]
    pub status: Option<String>,
    #[serde(default)]
    pub hint: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct MemoryApplyRuntime {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub detail: Option<String>,
    #[serde(default)]
    pub state: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct MemoryItem {
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub subject: String,
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub body: String,
    #[serde(default)]
    pub key_insight: String,
    #[serde(default)]
    pub timestamp: Option<String>,
    #[serde(default)]
    pub score: Option<f64>,
    #[serde(default)]
    pub session_id: Option<String>,
    #[serde(default)]
    pub profile_data: Option<Map<String, Value>>,
    #[serde(default)]
    pub quality_score: Option<f64>,
    #[serde(default)]
    pub confidence: Option<f64>,
    #[serde(default)]
    pub maturity_score: Option<f64>,
}

#[derive(Deserialize)]
pub struct MemoryList {
    #[serde(default)]
    pub items: Vec<MemoryItem>,
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub page: u64,
    #[serde(default)]
    pub page_size: u64,
    #[serde(default)]
    pub next_page: Option<u64>,
    #[serde(default)]
    pub note: Option<String>,
}

#[derive(Clone, Deserialize)]
pub struct DagRunRow {
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub task_summary: Option<String>,
    #[serde(default)]
    pub status: String,
}

#[derive(Deserialize)]
pub struct DagRunList {
    #[serde(default)]
    pub tasks: Vec<DagRunRow>,
}

#[derive(Clone, Default, Deserialize)]
pub struct DagSnapshotNode {
    pub node: String,
    #[serde(default)]
    pub subagent: String,
    /// The nodes this one waits for: the edges of the graph.
    #[serde(default)]
    pub depends_on: Vec<String>,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub node_summary: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub instance: Option<String>,
    #[serde(default)]
    pub attempt_agents: Option<Vec<String>>,
    #[serde(default)]
    pub started_at: Option<i64>,
    #[serde(default)]
    pub ended_at: Option<i64>,
    #[serde(default)]
    pub prompt_template: Option<String>,
    #[serde(default)]
    pub inputs: Option<Map<String, Value>>,
    #[serde(default)]
    pub selected_routes: Option<Vec<String>>,
    #[serde(default)]
    pub reason: Option<String>,
}

#[derive(Clone, Default, Deserialize)]
pub struct DagSummary {
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub completed: u64,
    #[serde(default)]
    pub failed: u64,
    #[serde(default)]
    pub skipped: u64,
    #[serde(default)]
    pub cancelled: u64,
}

#[derive(Clone, Deserialize)]
pub struct DagRunSnapshot {
    pub run_id: String,
    #[serde(default)]
    pub finalized: bool,
    #[serde(default)]
    pub task_summary: Option<String>,
    #[serde(default)]
    pub files: Vec<DagSnapshotNode>,
    #[serde(default)]
    pub summary: DagSummary,
}

#[derive(Deserialize)]
pub struct DagGet {
    pub run: DagRunSnapshot,
}

/// One node of a graph run, read in full: what it was asked, what it did and
/// what it answered.
#[derive(Clone, Deserialize)]
pub struct DagNodeDetail {
    pub run_id: String,
    #[serde(default)]
    pub node: String,
    /// What the node was asked.
    #[serde(default)]
    pub prompt: Option<String>,
    #[serde(default)]
    pub prompt_file: Option<String>,
    /// What the node answered.
    #[serde(default)]
    pub output: Option<String>,
    #[serde(default)]
    pub output_file: Option<String>,
    #[serde(default)]
    pub output_chars: usize,
    #[serde(default)]
    pub output_truncated: bool,
    #[serde(default)]
    pub status: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
    /// The node's own conversation, in the shape the delegated calls carry.
    #[serde(default)]
    pub messages: Vec<SubagentMessage>,
}

/// What `dag.node` answers: the node it read.
#[derive(Deserialize)]
pub struct DagNodeReply {
    pub node: DagNodeDetail,
}

#[derive(Clone, Deserialize)]
pub struct TaskBoardCard {
    pub session_key: String,
    #[serde(default)]
    pub session_title: String,
    pub group_id: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub created_at: i64,
    #[serde(default)]
    pub updated_at: i64,
    #[serde(default)]
    pub running_since_ms: Option<i64>,
    #[serde(default)]
    pub events: u64,
    #[serde(default)]
    pub sub_agents: u64,
}

/// One page of a document, as the reader's side draws it.
#[derive(Clone, Copy, Default, Deserialize)]
pub struct KnowledgePageRow {
    #[serde(default)]
    pub number: u32,
    #[serde(default)]
    pub width: f64,
    #[serde(default)]
    pub height: f64,
}

/// Every page of one document, numbered and measured.
#[derive(Clone, Default, Deserialize)]
pub struct KnowledgePagesReply {
    #[serde(default)]
    pub pages: Vec<KnowledgePageRow>,
}

/// Whether a stop request reached running work in the given session.
#[derive(Clone, Default, Deserialize)]
pub struct SubagentStopReply {
    #[serde(default)]
    pub found: bool,
}

/// One step of a delegated task: what it was asked to do, the agent
/// that ran it, and the steps it waits for.
#[derive(Clone, Default, Deserialize)]
pub struct TaskNode {
    #[serde(default)]
    pub node_id: String,
    #[serde(default)]
    pub agent: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub started_at: Option<i64>,
    #[serde(default)]
    pub ended_at: Option<i64>,
    /// What the step was asked to do, in the reader's words.
    #[serde(default)]
    pub node_summary: Option<String>,
    /// The handle the step ran under: the steps sharing one handle share
    /// one conversation, and so one lane of the board.
    #[serde(default)]
    pub instance: Option<String>,
    /// The steps this one waits for: the edges of the board.
    #[serde(default)]
    pub depends_on: Vec<String>,
    /// How many tools the step called.
    #[serde(default)]
    pub tool_call_count: Option<i64>,
    #[serde(default)]
    pub instance_auto: bool,
    /// The agents that tried this step, in order, once it was reassigned.
    #[serde(default)]
    pub attempt_agents: Option<Vec<String>>,
    /// Why it failed, capped by the server.
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub tokens_in: Option<i64>,
    #[serde(default)]
    pub tokens_out: Option<i64>,
    #[serde(default)]
    pub has_output: Option<bool>,
    #[serde(default)]
    pub prompt_template: Option<String>,
    #[serde(default)]
    pub inputs: Option<Map<String, Value>>,
    #[serde(default)]
    pub skills: Vec<String>,
    #[serde(default)]
    pub mcps: Vec<String>,
    /// Why a branch left this step out.
    #[serde(default)]
    pub reason: Option<String>,
    /// What a decision step selected, once it has decided.
    #[serde(default)]
    pub selected_routes: Option<Vec<String>>,
    #[serde(default)]
    pub route_evidence: Option<String>,
    #[serde(default)]
    pub routes: Option<Vec<String>>,
    #[serde(default)]
    pub select: Option<String>,
    #[serde(default)]
    pub when: Option<String>,
    #[serde(default)]
    pub files: Vec<TaskFile>,
    #[serde(default)]
    pub carried_into: Option<String>,
}

/// One file a task step wrote, edited or removed.
#[derive(Clone, Default, Deserialize)]
pub struct TaskFile {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub op: String,
    #[serde(default)]
    pub add: i64,
    #[serde(default)]
    pub del: i64,
    #[serde(default)]
    pub size: Option<i64>,
}

/// How many steps of a task sit in each state.
#[derive(Clone, Default, Deserialize)]
pub struct TaskCounts {
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub pending: u64,
    #[serde(default)]
    pub running: u64,
    #[serde(default)]
    pub completed: u64,
    #[serde(default)]
    pub failed: u64,
    #[serde(default)]
    pub skipped: u64,
    #[serde(default)]
    pub cancelled: u64,
    #[serde(default)]
    pub interrupted: u64,
    #[serde(default)]
    pub exception: u64,
    #[serde(default)]
    pub not_executed: u64,
    #[serde(default)]
    pub carried: u64,
}

/// Where a replanned run went on.
#[derive(Clone, Default, Deserialize)]
pub struct TaskReplan {
    #[serde(default)]
    pub run_id: String,
    #[serde(default)]
    pub from_node: Option<String>,
    #[serde(default)]
    pub reason: Option<String>,
    #[serde(default)]
    pub started: bool,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub carried: Option<Vec<String>>,
}

#[derive(Clone, Default, Deserialize)]
pub struct TaskRow {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub agent: Option<String>,
    /// The handle the work committed under. A spawn is stopped by it.
    #[serde(default)]
    pub handle: Option<String>,
    #[serde(default)]
    pub task_summary: Option<String>,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub started_at: Option<i64>,
    #[serde(default)]
    pub ended_at: Option<i64>,
    #[serde(default)]
    pub replan: Option<TaskReplan>,
    #[serde(default)]
    pub counts: TaskCounts,
    #[serde(default)]
    pub nodes: Vec<TaskNode>,
}

#[derive(Deserialize)]
pub struct TaskList {
    #[serde(default)]
    pub tasks: Vec<TaskRow>,
}

#[derive(Clone, Default, Deserialize)]
pub struct DagStartedNode {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub subagent: String,
}

#[derive(Clone, Default, Deserialize)]
pub struct DagDoneFile {
    #[serde(default)]
    pub node: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub subagent: Option<String>,
}

#[derive(Deserialize)]
pub struct TaskBoards {
    #[serde(default)]
    pub cards: Vec<TaskBoardCard>,
    #[serde(default)]
    pub completed_count: u64,
    #[serde(default)]
    pub needs_you_count: u64,
}

/// A Task as a progress step names it.
#[derive(Clone, Default, Deserialize)]
pub struct TaskLinkRef {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub summary: String,
}

/// One step of a task group, with the questions it waits on.
#[derive(Clone, Default, Deserialize)]
pub struct TaskStepRow {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub turn_at: String,
    #[serde(default)]
    pub turn_id: Option<String>,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub questions: Vec<String>,
    #[serde(default)]
    pub tasks: Vec<TaskLinkRef>,
}

/// One task group on a session's board.
#[derive(Clone, Default, Deserialize)]
pub struct TaskGroupRow {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub created_at: i64,
    #[serde(default)]
    pub updated_at: i64,
    #[serde(default)]
    pub steps: Vec<TaskStepRow>,
}

/// A dispatch on a conversation's board that no task group places yet.
#[derive(Clone, Default, Deserialize)]
pub struct PendingDispatch {
    #[serde(default)]
    pub handle: String,
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub turn_at: String,
    #[serde(default)]
    pub turn_id: Option<String>,
}

/// The groups of one session's board.
#[derive(Clone, Default, Deserialize)]
pub struct TaskBoardData {
    #[serde(default)]
    pub version: u64,
    #[serde(default)]
    pub groups: Vec<TaskGroupRow>,
    #[serde(default)]
    pub unassigned: Vec<PendingDispatch>,
}

/// One session's task board, read in full.
#[derive(Clone, Default, Deserialize)]
pub struct TaskBoardReply {
    #[serde(default)]
    pub board: TaskBoardData,
    pub change_seq: Option<i64>,
    pub board_epoch: Option<String>,
    #[serde(default)]
    pub lineage: BTreeMap<String, String>,
    #[serde(default)]
    pub updating: bool,
}

/// What one board write changed.
#[derive(Clone, Default, Deserialize)]
pub struct TaskBoardDelta {
    pub session_key: String,
    pub change_seq: i64,
    pub board_epoch: Option<String>,
    #[serde(default)]
    pub upserted_groups: Vec<TaskGroupRow>,
    #[serde(default)]
    pub removed_groups: Vec<String>,
    #[serde(default)]
    pub unassigned: Option<Vec<PendingDispatch>>,
    #[serde(default)]
    pub lineage: Option<BTreeMap<String, String>>,
}

#[derive(Deserialize)]
#[serde(untagged)]
pub enum BoardUpdate {
    Snapshot {
        session_key: String,
        board: TaskBoardData,
        #[serde(default)]
        lineage: BTreeMap<String, String>,
    },
    Delta(TaskBoardDelta),
}

/// What a board write answers with: the whole board for a client that does
/// not read deltas, the groups it changed for one that does.
#[derive(Clone, Deserialize)]
pub enum BoardReply {
    Snapshot(TaskBoardReply),
    Delta(TaskBoardDelta),
}

/// Read what a board write answered with.
pub fn parse_board_reply(value: Value) -> Option<BoardReply> {
    if value.get("board").is_some() {
        serde_json::from_value::<TaskBoardReply>(value)
            .ok()
            .map(BoardReply::Snapshot)
    } else {
        serde_json::from_value::<TaskBoardDelta>(value)
            .ok()
            .map(BoardReply::Delta)
    }
}

#[derive(Clone, Deserialize)]
pub struct FsEntry {
    pub name: String,
    #[serde(default)]
    pub dir: bool,
    #[serde(default)]
    pub size: u64,
}

#[derive(Deserialize)]
pub struct FsList {
    #[serde(default)]
    pub root: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub entries: Vec<FsEntry>,
}

/// One subdirectory the folder browser can enter and, when `ok`, choose.
#[derive(Clone, Deserialize, Default)]
pub struct FsDirEntry {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub ok: bool,
}

/// One directory the folder browser is standing in: where one level up
/// goes, the home folder, the filesystem roots while standing on one, and
/// the subdirectories below.
#[derive(Clone, Deserialize, Default)]
pub struct FsDirsReply {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub parent: Option<String>,
    #[serde(default)]
    pub home: String,
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub roots: Vec<FsDirEntry>,
    #[serde(default)]
    pub entries: Vec<FsDirEntry>,
}

#[derive(Deserialize)]
pub struct FsRead {
    #[serde(default)]
    pub content: String,
    #[serde(default)]
    pub truncated: bool,
    #[serde(default)]
    pub size: u64,
}

/// One skill's metadata, as the inspector answers it: where it lives and the
/// body of its SKILL.md.
#[derive(Deserialize, Default)]
pub struct SkillDetail {
    #[serde(default)]
    pub info: SkillDetailInfo,
}

#[derive(Deserialize, Default)]
pub struct SkillDetailInfo {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub body: String,
    #[serde(default)]
    pub always: bool,
    #[serde(default)]
    pub hub: bool,
    #[serde(default)]
    pub hub_id: String,
    #[serde(default)]
    pub files: Vec<String>,
    #[serde(default)]
    pub install: Option<SkillInstall>,
}

/// The stamp the hub leaves beside an installed skill, on the inspector's
/// answer: when it came, which version and how it was installed.
#[derive(Clone, Deserialize, Default)]
pub struct SkillInstall {
    #[serde(default)]
    pub installed_at: Option<String>,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub trigger: String,
    #[serde(default)]
    pub score_safety: Option<f64>,
}

/// The answer to removing a hub-installed skill.
#[derive(Deserialize, Default)]
pub struct SkillhubRemoveReply {
    #[serde(default)]
    pub removed: bool,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub scope: String,
}

/// One Skillhub entry as a search row carries it.
#[derive(Clone, Deserialize, Default)]
pub struct HubItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub skill_id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub source_url: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub quality_score: f64,
    #[serde(default)]
    pub install_count: u64,
    #[serde(default)]
    pub github_star: u64,
    #[serde(default)]
    pub license: String,
    #[serde(default)]
    pub tags: Vec<String>,
    #[serde(default)]
    pub installed: bool,
    #[serde(default)]
    pub installed_name: String,
}

/// One page of Skillhub search results.
#[derive(Clone, Deserialize, Default)]
pub struct HubSearchResult {
    #[serde(default)]
    pub items: Vec<HubItem>,
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub page: u64,
    #[serde(default)]
    pub limit: u64,
    #[serde(default)]
    pub base_url: String,
}

/// The three quality sub-scores of one Skillhub entry.
#[derive(Clone, Deserialize, Default)]
pub struct HubSubscores {
    #[serde(default)]
    pub utility: i64,
    #[serde(default)]
    pub robustness: i64,
    #[serde(default)]
    pub safety: i64,
    #[serde(default)]
    pub flags: Vec<String>,
}

/// One Skillhub entry with its body and quality breakdown.
#[derive(Clone, Deserialize, Default)]
pub struct HubDetail {
    #[serde(flatten)]
    pub item: HubItem,
    #[serde(default)]
    pub files: Vec<String>,
    #[serde(default)]
    pub skill_md: String,
    #[serde(default)]
    pub body_tokens: u64,
    #[serde(default)]
    pub subscores: HubSubscores,
}

/// The counts the routing box shows beside the Skillhub switch.
#[derive(Clone, Deserialize, Default)]
pub struct HubStats {
    #[serde(default)]
    pub searched: u64,
    #[serde(default)]
    pub used: u64,
}

/// What a Skillhub install landed on disk.
#[derive(Clone, Deserialize, Default)]
pub struct HubInstallResult {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub files: Vec<String>,
    #[serde(default)]
    pub skipped: Vec<String>,
    #[serde(default)]
    pub replaced: bool,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub install_count: u64,
    #[serde(default)]
    pub scope: String,
    #[serde(default)]
    pub skill_name: String,
}

/// The extension surface: the tools the loop offers and the MCP servers it
/// talks to, with the live connection state of each server.
#[derive(Deserialize)]
pub struct ExtList {
    #[serde(default)]
    pub tools: Vec<ExtTool>,
    #[serde(default)]
    pub mcp: Vec<McpServer>,
    #[serde(default)]
    pub skills: Vec<ExtSkill>,
}

/// One skill as the runtime sees it: where it came from and whether the
/// operator has switched it off.
#[derive(Clone, Deserialize)]
pub struct ExtSkill {
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub always: bool,
    #[serde(default)]
    pub hub: bool,
    #[serde(default)]
    pub hub_id: String,
    #[serde(default)]
    pub blocked: bool,
}

/// The project skills found under a chosen folder's `.agents/skills`, and
/// whether the runtime offers project skills at all.
#[derive(Deserialize)]
pub struct ProjectSkillsReply {
    #[serde(default)]
    pub project_dir: String,
    #[serde(default = "default_true")]
    pub project_skills_enabled: bool,
    #[serde(default)]
    pub project_skills: Vec<ExtSkill>,
}

#[derive(Clone, Deserialize)]
pub struct ExtTool {
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub mcp_server: Option<String>,
    #[serde(default)]
    pub needs: Option<ToolNeed>,
    #[serde(default)]
    pub builtin: Option<bool>,
}

/// A tool that exists but is withheld for want of a setting.
#[derive(Clone, Deserialize)]
pub struct ToolNeed {
    pub setting: String,
    #[serde(default)]
    pub env: Option<String>,
}

/// The Agent Plugin packages the host can see, and the configured paths
/// that hold none.
#[derive(Deserialize)]
pub struct AgentPluginList {
    #[serde(default)]
    pub packages: Vec<AgentPluginRow>,
    #[serde(default)]
    pub problems: Vec<AgentPluginPathProblem>,
}

/// One installed package: the skills it brings and the MCP servers it runs.
#[derive(Deserialize)]
pub struct AgentPluginRow {
    pub name: String,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub notes: Vec<String>,
    #[serde(default)]
    pub skills: Vec<String>,
    #[serde(default)]
    pub skills_imported: bool,
    #[serde(default)]
    pub problems: Vec<String>,
    #[serde(default)]
    pub mcp: AgentPluginMcp,
}

/// The MCP servers a package brings, and whether this host may start them.
#[derive(Deserialize, Default)]
pub struct AgentPluginMcp {
    #[serde(default)]
    pub servers: Vec<AgentPluginServer>,
    #[serde(default)]
    pub allowed: bool,
    #[serde(default)]
    pub live: bool,
    #[serde(default)]
    pub problems: Vec<String>,
}

#[derive(Deserialize)]
pub struct AgentPluginServer {
    pub name: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub error: Option<String>,
}

/// A configured path that holds no usable package.
#[derive(Deserialize)]
pub struct AgentPluginPathProblem {
    pub path: String,
    #[serde(default)]
    pub reason: String,
}

/// The reply of a plugin-hub call: the server it touched and the state it
/// settled in.
#[derive(Deserialize)]
pub struct PlugReply {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub enabled: Option<bool>,
    #[serde(default)]
    pub mcp: Option<McpServer>,
}

/// One catalogue entry as the plugin market returns it: the raw catalogue
/// object, read for the MCP contribution's connection and credential fields.
#[derive(Deserialize)]
pub struct PlughubDetailReply {
    #[serde(default)]
    pub item: Value,
    #[serde(default)]
    pub installed: bool,
}

#[derive(Clone, Deserialize)]
pub struct McpServer {
    pub name: String,
    #[serde(default)]
    pub transport: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub connected: bool,
    #[serde(default)]
    pub tool_count: u64,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub auth_url: Option<String>,
    #[serde(default)]
    pub auth: Option<String>,
    #[serde(default)]
    pub credentialed: Option<bool>,
}

#[derive(Deserialize)]
pub struct SystemVersion {
    #[serde(default)]
    pub raven_version: String,
    #[serde(default)]
    pub server_version: String,
    #[serde(default)]
    pub schema_version: String,
    #[serde(default)]
    pub update_available: Option<bool>,
    #[serde(default)]
    pub latest_version: Option<String>,
}

#[derive(Deserialize)]
pub struct SettingsGet {
    #[serde(default)]
    pub config_path: String,
    #[serde(default)]
    pub settings: Map<String, Value>,
    #[serde(default)]
    pub context_window_tokens: Option<u64>,
    #[serde(default)]
    pub skill_hub_on: bool,
    #[serde(default = "default_true")]
    pub project_skills_on: bool,
    #[serde(default)]
    pub picture_search: Option<PictureSearch>,
}

/// Whether the deck engine's picture search has a working vendor, as the
/// gateway resolves it: absent from older gateways, which must not read as
/// broken.
#[derive(Clone, Default, Deserialize)]
pub struct PictureSearch {
    #[serde(default)]
    pub vendor: String,
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub fallback: bool,
}

#[derive(Clone, Default, Deserialize)]
pub struct EverosSection {
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub api_key_set: bool,
    #[serde(default)]
    pub env_managed: bool,
    #[serde(default)]
    pub follows_main: bool,
}

#[derive(Clone, Deserialize)]
pub struct EverosRoles {
    #[serde(default = "default_true")]
    pub available: bool,
    #[serde(default)]
    pub note: Option<String>,
    #[serde(default)]
    pub sections: BTreeMap<String, EverosSection>,
    #[serde(default)]
    pub reason: Option<String>,
    #[serde(default = "default_true")]
    pub owned: bool,
    #[serde(default)]
    pub supports: BTreeMap<String, Vec<String>>,
    #[serde(default)]
    pub required: Vec<String>,
}

impl Default for EverosRoles {
    fn default() -> Self {
        Self {
            available: false,
            note: None,
            sections: BTreeMap::new(),
            reason: None,
            owned: true,
            supports: BTreeMap::new(),
            required: Vec::new(),
        }
    }
}

#[derive(Deserialize)]
pub struct SystemUpgrade {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub from_version: String,
    #[serde(default)]
    pub to_version: String,
    #[serde(default)]
    pub relaunch: bool,
}

#[derive(Clone, Deserialize)]
pub struct CronJob {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub enabled: bool,
    pub kind: String,
    #[serde(default)]
    pub expr: String,
    #[serde(default)]
    pub every_ms: Option<u64>,
    #[serde(default)]
    pub at_ms: Option<u64>,
    #[serde(default)]
    pub tz: String,
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub next_run_at_ms: Option<u64>,
    #[serde(default)]
    pub last_run_at_ms: Option<u64>,
    #[serde(default)]
    pub last_status: Option<String>,
    #[serde(default)]
    pub last_error: Option<String>,
}

#[derive(Deserialize)]
pub struct CronList {
    #[serde(default)]
    pub jobs: Vec<CronJob>,
}

#[derive(Deserialize)]
pub struct CronEnabled {
    #[serde(default)]
    pub enabled: bool,
}

#[derive(Deserialize)]
pub struct CronDeleted {
    #[serde(default)]
    pub deleted: bool,
}

#[derive(Deserialize)]
pub struct CronRun {
    #[serde(default)]
    pub ok: bool,
}

/// One recorded run of a job, as `cron.runs` sends it.
#[derive(Clone, Deserialize)]
pub struct CronRunEntry {
    #[serde(default)]
    pub at_ms: Option<u64>,
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub preview: String,
}

#[derive(Deserialize)]
pub struct CronRuns {
    #[serde(default)]
    pub runs: Vec<CronRunEntry>,
    #[serde(default)]
    pub session_id: String,
}

/// What `cron.save` answers: the job as it now stands, and how the write
/// landed.
#[derive(Deserialize)]
pub struct CronSaved {
    pub job: CronJob,
    #[serde(default)]
    pub outcome: String,
}

#[derive(Clone, Deserialize)]
pub struct SettingsUsage {
    pub days: u64,
    pub from: String,
    pub to: String,
    #[serde(default)]
    pub daily: Vec<DailyUsage>,
    pub llm: LlmUsage,
    pub tools: ToolUsage,
}

#[derive(Default, Deserialize)]
pub struct SessionInfo {
    #[serde(default)]
    pub running: bool,
    pub title: Option<String>,
    /// The knowledge bases this session's turns may search: the reader's
    /// choice, and the only way material reaches the search tool.
    #[serde(default)]
    pub knowledge_bases: Vec<String>,
}

#[derive(Deserialize)]
pub struct SessionOpen {
    pub session_id: String,
    #[serde(default)]
    pub info: SessionInfo,
    #[serde(default)]
    pub messages: Vec<StoredMessage>,
}

#[derive(Deserialize)]
pub struct StoredMessage {
    pub role: String,
    pub text: Option<String>,
    #[serde(default)]
    pub reasoning_content: Option<String>,
    #[serde(default)]
    pub tool_calls: Option<Vec<WireToolCall>>,
    #[serde(default)]
    pub tool_call_id: Option<String>,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub diff: Option<String>,
    #[serde(default)]
    pub file_removed: Option<Vec<FileRemoval>>,
    #[serde(default)]
    pub file_written: Option<Vec<FileWritten>>,
    #[serde(default)]
    pub delegated: Option<DelegatedRun>,
    /// The graph a delegated call started, when the row started one.
    #[serde(default)]
    pub dag_run_id: Option<String>,
    #[serde(default)]
    pub spawn_task_id: Option<String>,
    #[serde(default)]
    pub origin: Option<String>,
    #[serde(default)]
    pub notice: Option<TranscriptNotice>,
    /// When the message was written: the server's own wall clock, with no
    /// zone attached.
    #[serde(default)]
    pub timestamp: Option<String>,
}

/// A note the runtime wrote on an assistant entry: the model reads the text
/// under it, a reader must not.
#[derive(Clone, Deserialize)]
pub struct TranscriptNotice {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub detail: Option<String>,
}

/// The delivery attached to a stored user entry or a live turn boundary.
#[derive(Clone, Deserialize)]
pub struct DelegatedRun {
    pub content: Option<String>,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub agent: Option<String>,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub run_id: Option<String>,
    #[serde(default)]
    pub node_id: Option<String>,
    #[serde(default)]
    pub output: Option<String>,
    #[serde(default)]
    pub output_truncated: Option<bool>,
}

/// One stored tool call, as the transcript reads it: the call's id, its name
/// and its arguments as the gateway wrote them down.
#[derive(Clone, Deserialize)]
pub struct WireToolCall {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub arguments: String,
}

#[derive(Deserialize)]
pub struct Subscription {
    pub subscription_id: String,
    #[serde(default)]
    pub running: bool,
}

#[derive(Deserialize)]
pub struct Sent {
    pub turn_id: String,
    pub accepted: bool,
}

#[derive(Deserialize)]
pub struct Cancelled {
    pub cancelled: bool,
}

#[derive(Clone, Deserialize)]
pub struct Approval {
    pub approval_id: String,
    pub conversation_id: Option<String>,
    pub command: String,
    pub description: String,
    #[serde(default)]
    pub kind: String,
    /// The shell command family that words the request, when it names one.
    #[serde(default)]
    pub family: String,
    /// The prefix the runtime found safe to offer for persisting: the rule an
    /// "always allow" answer would save. Empty when the request offers none.
    #[serde(default)]
    pub suggested_pattern: String,
    pub origin: Option<ApprovalOrigin>,
    #[serde(default)]
    pub evidence: Value,
}

#[derive(Clone, Deserialize)]
pub struct ApprovalOrigin {
    #[serde(default)]
    pub kind: String,
    pub name: String,
}

impl Approval {
    /// What the reader can answer this request with besides deny and allow
    /// once. A change to Raven's own configuration asks every time, so it
    /// carries neither.
    pub fn grant(&self) -> Option<Grant> {
        if self.kind == "config.change" {
            return None;
        }
        let pattern = self.suggested_pattern.trim();
        if pattern.is_empty() {
            Some(Grant::Session)
        } else {
            Some(Grant::Always(pattern.to_owned()))
        }
    }
}

#[derive(Deserialize)]
pub struct ApprovalList {
    pub requests: Vec<Approval>,
}

#[derive(Deserialize)]
pub struct ApprovalResult {
    pub ok: bool,
}

/// The broader grant an approval can carry: a saved rule when the runtime
/// suggested one, the conversation otherwise.
#[derive(Clone, Debug, PartialEq)]
pub enum Grant {
    Session,
    Always(String),
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Decision {
    Allow,
    AllowSession,
    AllowAlways,
    Deny,
}

impl Decision {
    pub fn wire(self) -> &'static str {
        match self {
            Self::Allow => "allow",
            Self::AllowSession => "allow_session",
            Self::AllowAlways => "allow_always",
            Self::Deny => "deny",
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "method", content = "params")]
pub enum Push {
    #[serde(rename = "event")]
    Event {
        subscription_id: String,
        event: TurnEvent,
    },
    #[serde(rename = "approval.request")]
    Approval(Approval),
    #[serde(rename = "approval.closed")]
    ApprovalClosed {
        approval_id: String,
        #[serde(default)]
        reason: String,
    },
    #[serde(rename = "clarify.request")]
    Clarify(ClarifyRequest),
    #[serde(rename = "clarify.closed")]
    ClarifyClosed {
        #[serde(default)]
        conversation_id: String,
        request_id: String,
    },
    #[serde(rename = "credential.request")]
    Credential(CredentialRequest),
    #[serde(rename = "credential.closed")]
    CredentialClosed {
        conversation_id: String,
        request_id: String,
    },
    #[serde(rename = "confirm.request")]
    Confirm(ConfirmRequest),
    #[serde(rename = "browser.frame")]
    BrowserFrame(BrowserFramePush),
    #[serde(skip)]
    BrowserFavicon { origin: String, png: String },
    #[serde(rename = "mcp.status")]
    McpStatus(McpServer),
    /// The memory backend's own health: it stopped writing, or it writes
    /// again. A fact about the server rather than about a conversation.
    #[serde(rename = "memory.health")]
    MemoryHealth {
        ok: Option<bool>,
        #[serde(default)]
        error: Option<String>,
    },
    /// A newer Raven is out. The gateway says so to every client it reaches.
    #[serde(rename = "system.update_available")]
    UpdateAvailable { latest_version: String },
    #[serde(untagged)]
    Other(serde::de::IgnoredAny),
}

/// What a turn measured: the context window it filled and the window it had.
/// The window is 0 when the engine could not place it, which is the empty
/// state rather than a borrowed number.
#[derive(Deserialize, Default, Clone, Copy)]
pub struct TurnUsage {
    #[serde(default)]
    pub context_used: u64,
    #[serde(default)]
    pub context_max: u64,
    /// The window divided, when the engine measured the request it sent.
    #[serde(default)]
    pub context_parts: Option<CtxParts>,
}

/// The window divided: tokens by part. The tools key is the tool prompt, the
/// schemas sent beside the messages; the traffic the turn spent on the calls
/// is its own key.
#[derive(Deserialize, Default, Clone, Copy)]
pub struct CtxParts {
    #[serde(default)]
    pub system: u64,
    #[serde(default)]
    pub reasoning: u64,
    #[serde(default)]
    pub tools: u64,
    #[serde(default)]
    pub tool_calls: u64,
    #[serde(default)]
    pub conversation: u64,
    #[serde(default)]
    pub files: u64,
    #[serde(default)]
    pub memory: u64,
    #[serde(default)]
    pub skills: u64,
}

#[derive(Deserialize)]
#[serde(tag = "type", content = "payload")]
pub enum TurnEvent {
    #[serde(rename = "message.start")]
    User {
        turn_id: String,
        #[serde(default)]
        content: String,
        target: Option<Value>,
    },
    #[serde(rename = "turn.started")]
    Started {
        turn_id: String,
        delegated: Option<DelegatedRun>,
        target: Option<Value>,
    },
    #[serde(rename = "episode.start")]
    Episode { index: u64 },
    #[serde(rename = "notice")]
    Notice {
        kind: String,
        #[serde(default)]
        detail: String,
        #[serde(default)]
        transient: bool,
        target: Option<Value>,
    },
    #[serde(rename = "session.naming_ended")]
    NamingEnded { session_id: String, reason: String },
    #[serde(rename = "cron.delivered")]
    CronDelivered { name: String },
    #[serde(rename = "cron.missed")]
    CronMissed { count: u64 },
    #[serde(rename = "tasks.board_updated")]
    BoardUpdated(BoardUpdate),
    #[serde(rename = "tasks.board_updating")]
    BoardUpdating { session_key: String, updating: bool },
    #[serde(rename = "token.delta")]
    Token { text: String, target: Option<Value> },
    #[serde(rename = "thinking.delta")]
    Thinking { text: String },
    #[serde(rename = "tool.start")]
    Tool {
        tool_call_id: String,
        name: String,
        #[serde(default)]
        arguments: Map<String, Value>,
        #[serde(default)]
        display: Option<String>,
    },
    #[serde(rename = "tool.complete")]
    ToolDone {
        tool_call_id: String,
        #[serde(default)]
        result_preview: String,
        #[serde(default)]
        truncated: bool,
        #[serde(default = "default_true")]
        ok: bool,
        /// What the call wants a reader to know beside its words: the
        /// passages a knowledge search found, and the like.
        #[serde(default)]
        metadata: Option<Value>,
        #[serde(default)]
        diff: Option<String>,
        #[serde(default)]
        file_change: Option<FileChange>,
        #[serde(default)]
        file_removed: Option<Vec<FileRemoval>>,
        #[serde(default)]
        file_written: Option<Vec<FileWritten>>,
    },
    #[serde(rename = "message.complete")]
    Complete {
        turn_id: String,
        target: Option<Value>,
        /// What the turn measured: the window it filled and the window it had.
        #[serde(default)]
        usage: Option<TurnUsage>,
    },
    #[serde(rename = "error")]
    Error {
        code: Option<i64>,
        reason: Option<String>,
        turn_id: Option<String>,
        message: String,
        target: Option<Value>,
    },
    #[serde(rename = "session.titled")]
    Named { session_id: String, title: String },
    #[serde(rename = "subagent.delivered")]
    Delivered(DelegatedRun),
    #[serde(rename = "message.injected")]
    Injected {
        turn_id: String,
        target: Option<Value>,
        #[serde(default)]
        content: String,
    },
    #[serde(rename = "subagent.status")]
    SubagentStatus {
        task_id: String,
        #[serde(default)]
        tool_call_id: Option<String>,
        #[serde(default)]
        agent: String,
        #[serde(default)]
        label: String,
        #[serde(default)]
        status: String,
        #[serde(default)]
        call_id: Option<String>,
        #[serde(default)]
        instance: Option<String>,
        #[serde(default)]
        started_at: Option<i64>,
        #[serde(default)]
        ended_at: Option<i64>,
    },
    #[serde(rename = "dag.run_started")]
    DagRunStarted {
        run_id: String,
        #[serde(default)]
        tool_call_id: Option<String>,
        #[serde(default)]
        nodes: Vec<DagStartedNode>,
    },
    #[serde(rename = "dag.node_updated")]
    DagNodeUpdated {
        run_id: String,
        node: String,
        #[serde(default)]
        status: String,
        #[serde(default)]
        started_at: Option<i64>,
        #[serde(default)]
        ended_at: Option<i64>,
        #[serde(default)]
        subagent: Option<String>,
    },
    #[serde(rename = "dag.run_completed")]
    DagRunCompleted {
        run_id: String,
        #[serde(default)]
        files: Vec<DagDoneFile>,
    },
    #[serde(rename = "dag.run_replanned")]
    DagRunReplanned { run_id: String },
    #[serde(untagged)]
    Other(serde::de::IgnoredAny),
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_a_clarify_request() {
        let push: Push = serde_json::from_value(json!({
            "jsonrpc": "2.0",
            "method": "clarify.request",
            "params": {
                "conversation_id": "tui:one",
                "request_id": "ask-1",
                "question": "Which file?",
                "choices": ["a.rs", "b.rs"],
                "header": "Pick a file",
                "recommended": "a.rs",
                "multi_select": false,
                "timeout_s": 600,
                "index": 0,
                "total": 2,
                "batch": []
            }
        }))
        .expect("clarify request parses");
        match push {
            Push::Clarify(request) => {
                assert_eq!(request.request_id, "ask-1");
                assert_eq!(request.current.choices(), ["a.rs", "b.rs"]);
                assert!(!request.current.multi_select);
            }
            _ => panic!("expected a clarify request"),
        }
    }

    #[test]
    fn parses_credential_request_and_close() {
        let push: Push = serde_json::from_value(json!({
            "method": "credential.request",
            "params": {
                "request_id": "cred-1",
                "conversation_id": "tui:one",
                "turn_id": "turn-1",
                "label": "API key",
                "note": "Used for the test provider.",
                "replaces": true
            }
        }))
        .expect("credential request parses");
        match push {
            Push::Credential(request) => {
                assert_eq!(request.label, "API key");
                assert!(request.replaces);
            }
            _ => panic!("expected a credential request"),
        }

        let closed: Push = serde_json::from_value(json!({
            "method": "credential.closed",
            "params": {
                "request_id": "cred-1",
                "conversation_id": "tui:one",
                "reason": "saved"
            }
        }))
        .expect("credential close parses");
        match closed {
            Push::CredentialClosed {
                conversation_id,
                request_id,
            } => {
                assert_eq!(conversation_id, "tui:one");
                assert_eq!(request_id, "cred-1");
            }
            _ => panic!("expected a credential close"),
        }
    }

    #[test]
    fn parses_a_confirm_request_without_a_conversation() {
        let push: Push = serde_json::from_value(json!({
            "method": "confirm.request",
            "params": {
                "request_id": "confirm-1",
                "prompt": "Delete the archive?",
                "default": false
            }
        }))
        .expect("confirm request parses");
        match push {
            Push::Confirm(request) => {
                assert_eq!(request.request_id, "confirm-1");
                assert!(!request.default);
                assert!(request.conversation_id.is_none());
            }
            _ => panic!("expected a confirm request"),
        }
    }

    #[test]
    fn an_approval_carries_the_grant_it_can_offer() {
        let push: Push = serde_json::from_value(json!({
            "method": "approval.request",
            "params": {
                "approval_id": "ap-1",
                "conversation_id": "tui:one",
                "command": "git status",
                "description": "A read of the working tree.",
                "suggested_pattern": "git commit *",
                "kind": "shell.exec"
            }
        }))
        .expect("approval request parses");
        match push {
            Push::Approval(approval) => {
                assert_eq!(
                    approval.grant(),
                    Some(Grant::Always("git commit *".to_owned()))
                );
            }
            _ => panic!("expected an approval request"),
        }
    }

    #[test]
    fn an_approval_without_a_rule_offers_the_session_instead() {
        let approval = Approval {
            approval_id: "ap-2".into(),
            conversation_id: None,
            command: "cat notes.md".into(),
            description: String::new(),
            kind: "file.write".into(),
            family: String::new(),
            suggested_pattern: String::new(),
            origin: None,
            evidence: Value::Null,
        };
        assert_eq!(approval.grant(), Some(Grant::Session));
    }

    #[test]
    fn a_change_to_ravens_own_settings_asks_every_time() {
        let approval = Approval {
            approval_id: "ap-3".into(),
            conversation_id: None,
            command: "config set agents.default".into(),
            description: String::new(),
            kind: "config.change".into(),
            family: String::new(),
            suggested_pattern: "config ".into(),
            origin: None,
            evidence: Value::Null,
        };
        assert_eq!(approval.grant(), None);
    }
}

#[cfg(test)]
mod board_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn reads_a_board_write_as_a_delta_or_as_the_whole_board() {
        let delta = parse_board_reply(json!({
            "session_key": "s1",
            "change_seq": 4,
            "upserted_groups": [{
                "id": "g1",
                "title": "Cut the release",
                "status": "needs_you",
                "steps": [{"id": "s1", "title": "Checked", "questions": ["Which fix?"]}]
            }],
            "removed_groups": []
        }))
        .expect("the delta reads");
        let BoardReply::Delta(delta) = delta else {
            panic!("a delta reads as a delta");
        };
        assert_eq!(delta.session_key, "s1");
        assert_eq!(delta.upserted_groups.len(), 1);
        assert_eq!(delta.upserted_groups[0].steps[0].questions[0], "Which fix?");

        let snapshot = parse_board_reply(json!({
            "board": {"version": 2, "groups": []},
            "lineage": {},
            "updating": false
        }))
        .expect("the snapshot reads");
        let BoardReply::Snapshot(snapshot) = snapshot else {
            panic!("a snapshot reads as a snapshot");
        };
        assert_eq!(snapshot.board.version, 2);
    }
}

#[cfg(test)]
mod browser_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_browser_tabs_and_read_replies() {
        let tabs: BrowserTabsReply = serde_json::from_value(json!({
            "ok": true,
            "started": true,
            "tabs": [{
                "id": 1,
                "index": 0,
                "url": "https://example.test/",
                "title": "Example",
                "active": true,
                "loading": false
            }]
        }))
        .expect("tabs reply parses");
        assert_eq!(tabs.state.started, Some(true));
        assert_eq!(tabs.tabs.expect("tabs")[0].title, "Example");

        let read: BrowserReadReply = serde_json::from_value(json!({
            "ok": true,
            "started": true,
            "text": "Hello",
            "refs": [{
                "ref": "r1",
                "role": "link",
                "name": "Read more",
                "x": 4,
                "y": 8,
                "href": "/more"
            }],
            "console": [{"type": "log", "text": "loaded"}]
        }))
        .expect("read reply parses");
        assert_eq!(read.refs.expect("refs")[0].reference, "r1");
        assert_eq!(read.console.expect("console")[0].kind, "log");
    }
}

#[cfg(test)]
mod desk_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_tool_complete_file_changes() {
        let event: TurnEvent = serde_json::from_value(json!({
            "type": "tool.complete",
            "payload": {
                "tool_call_id": "call-1",
                "result_preview": "wrote notes.md",
                "truncated": false,
                "ok": true,
                "diff": "--- a/notes.md\n+++ b/notes.md\n",
                "file_change": {
                    "path": "/tmp/notes.md",
                    "before": "old\n",
                    "after": "new\n"
                },
                "file_written": [{
                    "path": "/tmp/report.txt",
                    "created": true,
                    "size": 12,
                    "lines": 2,
                    "added": 2,
                    "removed": 0,
                    "diff": "@@ -0,0 +1,2 @@\n+one\n+two\n"
                }]
            }
        }))
        .expect("tool.complete parses");
        match event {
            TurnEvent::ToolDone {
                file_change,
                file_written,
                diff,
                ..
            } => {
                let change = file_change.expect("file change");
                assert_eq!(change.path, "/tmp/notes.md");
                assert_eq!(change.before.as_deref(), Some("old\n"));
                assert_eq!(diff.as_deref(), Some("--- a/notes.md\n+++ b/notes.md\n"));
                let written = file_written.expect("file written");
                assert!(written[0].created);
                assert_eq!(written[0].added, Some(2));
            }
            _ => panic!("expected a tool completion"),
        }
    }

    #[test]
    fn parses_a_deliverables_list() {
        let reply: DeliverablesList = serde_json::from_value(json!({
            "files": [{
                "path": "/tmp/notes.md",
                "name": "notes.md",
                "title": "Desk notes",
                "description": "",
                "size": 42,
                "media_type": "text/markdown",
                "download_path": "/files/notes.md",
                "created_at": "2026-12-14T06:00:00Z",
                "missing": false
            }]
        }))
        .expect("deliverables parse");
        assert_eq!(reply.files[0].title.as_deref(), Some("Desk notes"));
        assert!(!reply.files[0].missing);
    }
}

#[cfg(test)]
mod onboard_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_setup_status_and_settings_set() {
        let status: SetupStatus = serde_json::from_value(json!({"provider_configured": false}))
            .expect("setup status parses");
        assert!(!status.provider_configured);

        let set: SettingsSet = serde_json::from_value(json!({
            "applied": true,
            "previous": null,
            "warning": "Search waits for a reload."
        }))
        .expect("settings.set parses");
        assert!(set.applied);
        assert_eq!(set.warning.as_deref(), Some("Search waits for a reload."));
    }
}

#[cfg(test)]
mod export_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_bugreport_status_and_turns() {
        let status: BugReportStatus = serde_json::from_value(json!({
            "report_id": "report-1",
            "phase": "deciding",
            "history": {"state": "on", "auto_kept": 1, "auto_redacted": 2},
            "items": [{
                "id": "i1",
                "kind": "suspected",
                "category": "api_key",
                "value": "sk-live-1234",
                "masked_sample": "sk-l***34",
                "count": 2,
                "sources": [{"label": "turn 1", "count": 2}],
                "linked": ["i2"]
            }]
        }))
        .expect("bugreport status parses");
        assert_eq!(status.phase, "deciding");
        let items = status.items.expect("items");
        assert_eq!(items[0].linked, ["i2"]);

        let turn: TrajectoryTurn = serde_json::from_value(json!({
            "trace_id": "trace-1",
            "number": 3,
            "start": "2026-12-14T06:00:00Z",
            "input_preview": "Check the deploy",
            "in_progress": false,
            "stopped_by": "wall_clock"
        }))
        .expect("turn parses");
        assert_eq!(turn.stopped_by.as_deref(), Some("wall_clock"));
    }

    #[test]
    fn serializes_a_bug_report_problem() {
        let problem = BugReportProblem {
            description: "It stopped".into(),
            expected: "A reply".into(),
            actual: "An error".into(),
            severity: "high".into(),
            steps: "Run a turn".into(),
            reporter: "tester".into(),
        };
        let value = serde_json::to_value(&problem).expect("problem serializes");
        assert_eq!(value["description"], "It stopped");
        assert_eq!(value["severity"], "high");
    }
}

#[cfg(test)]
mod composer_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_compress_clear_and_injected_events() {
        let reply: SessionCompressed = serde_json::from_value(json!({
            "before_messages": 4,
            "after_messages": 2,
            "before_tokens": 1200,
            "after_tokens": 400,
            "removed": 2,
            "summary": {"headline": "Archived 2 messages.", "noop": false}
        }))
        .expect("compress result parses");
        assert_eq!(reply.removed, 2);
        assert!(!reply.summary.noop);

        let cleared: SessionCleared =
            serde_json::from_value(json!({"session_id": "tui:x", "cleared": true}))
                .expect("clear result parses");
        assert!(cleared.cleared);

        let event: TurnEvent = serde_json::from_value(json!({
            "type": "message.injected",
            "payload": {"turn_id": "inject-1", "content": "Change direction"}
        }))
        .expect("injected event parses");
        match event {
            TurnEvent::Injected { content, .. } => assert_eq!(content, "Change direction"),
            _ => panic!("expected an injected event"),
        }
    }
}

#[cfg(test)]
mod upload_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_an_upload_result() {
        let reply: FsUpload = serde_json::from_value(json!({
            "path": "uploads/notes.md",
            "abs_path": "/home/u/uploads/notes.md",
            "size": 23
        }))
        .expect("upload result parses");
        assert_eq!(reply.abs_path, "/home/u/uploads/notes.md");
        assert_eq!(reply.size, 23);
    }
}

#[cfg(test)]
mod template_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_deck_template_replies() {
        let list: DeckTemplatesListReply = serde_json::from_value(json!({
            "templates": [{
                "name": "minimal",
                "label": "Minimal",
                "size": 1234,
                "cover": "data:image/jpeg;base64,abc"
            }],
            "available": true,
            "pending": false
        }))
        .expect("template list parses");
        assert!(list.available);
        assert_eq!(list.templates[0].label, "Minimal");

        let pages: DeckTemplatePagesReply =
            serde_json::from_value(json!({"pages": ["data:image/jpeg;base64,abc"]}))
                .expect("pages parse");
        assert_eq!(pages.pages.len(), 1);

        let pick: DeckTemplatePickReply = serde_json::from_value(json!({
            "path": "uploads/minimal.pptx",
            "abs_path": "/home/u/uploads/minimal.pptx",
            "size": 1234
        }))
        .expect("pick parses");
        assert_eq!(pick.abs_path, "/home/u/uploads/minimal.pptx");
    }
}

#[cfg(test)]
mod task_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_tasks_list_rows() {
        let reply: TaskList = serde_json::from_value(json!({
            "tasks": [
                {
                    "id": "call-1",
                    "kind": "spawn",
                    "agent": "helper",
                    "status": "running",
                    "started_at": 100,
                    "nodes": [{
                        "node_id": "call-1",
                        "agent": "helper",
                        "status": "running",
                        "started_at": 120
                    }]
                },
                {
                    "id": "20261215T101500123456Z-ab",
                    "kind": "dag",
                    "status": "running",
                    "nodes": []
                }
            ]
        }))
        .expect("tasks list parses");
        assert_eq!(reply.tasks.len(), 2);
        assert_eq!(reply.tasks[0].agent.as_deref(), Some("helper"));
        assert_eq!(reply.tasks[0].nodes[0].started_at, Some(120));
        assert_eq!(reply.tasks[1].kind, "dag");
    }

    #[test]
    fn parses_task_lifecycle_events() {
        let status: TurnEvent = serde_json::from_value(json!({
            "type": "subagent.status",
            "payload": {
                "task_id": "t1",
                "agent": "Raven-Code",
                "label": "Draft the notes",
                "status": "running",
                "call_id": "call-1",
                "instance": "helper-1",
                "started_at": 120
            }
        }))
        .expect("subagent.status parses");
        match status {
            TurnEvent::SubagentStatus {
                task_id,
                call_id,
                status,
                started_at,
                ..
            } => {
                assert_eq!(task_id, "t1");
                assert_eq!(call_id.as_deref(), Some("call-1"));
                assert_eq!(status, "running");
                assert_eq!(started_at, Some(120));
            }
            _ => panic!("expected subagent.status"),
        }

        let started: TurnEvent = serde_json::from_value(json!({
            "type": "dag.run_started",
            "payload": {
                "run_id": "run-1",
                "nodes": [{"id": "a", "subagent": "helper", "depends_on": []}]
            }
        }))
        .expect("dag.run_started parses");
        match started {
            TurnEvent::DagRunStarted { run_id, nodes, .. } => {
                assert_eq!(run_id, "run-1");
                assert_eq!(nodes[0].subagent, "helper");
            }
            _ => panic!("expected dag.run_started"),
        }

        let updated: TurnEvent = serde_json::from_value(json!({
            "type": "dag.node_updated",
            "payload": {
                "run_id": "run-1",
                "node": "a",
                "status": "running",
                "started_at": 400
            }
        }))
        .expect("dag.node_updated parses");
        match updated {
            TurnEvent::DagNodeUpdated {
                run_id,
                node,
                status,
                started_at,
                subagent,
                ..
            } => {
                assert_eq!(run_id, "run-1");
                assert_eq!(node, "a");
                assert_eq!(status, "running");
                assert_eq!(started_at, Some(400));
                assert!(subagent.is_none());
            }
            _ => panic!("expected dag.node_updated"),
        }

        let done: TurnEvent = serde_json::from_value(json!({
            "type": "dag.run_completed",
            "payload": {
                "run_id": "run-1",
                "dir": "/tmp/run",
                "summary": {},
                "files": [{"node": "a", "status": "failed", "error": "boom"}]
            }
        }))
        .expect("dag.run_completed parses");
        match done {
            TurnEvent::DagRunCompleted { run_id, files } => {
                assert_eq!(run_id, "run-1");
                assert_eq!(files[0].node, "a");
                assert_eq!(files[0].status, "failed");
            }
            _ => panic!("expected dag.run_completed"),
        }

        let replanned: TurnEvent = serde_json::from_value(json!({
            "type": "dag.run_replanned",
            "payload": {
                "run_id": "run-1",
                "replan_run_id": "run-2",
                "from_node": "b",
                "reason": "stuck"
            }
        }))
        .expect("dag.run_replanned parses");
        assert!(matches!(replanned, TurnEvent::DagRunReplanned { .. }));
    }
}

#[cfg(test)]
mod session_option_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_session_mode_and_effort_replies() {
        let mode: SessionModeReply = serde_json::from_value(json!({
            "mode": "high",
            "availableModes": [
                {"id": "medium", "name": "Standard"},
                {"id": "high", "description": "sub-agents run at high"}
            ]
        }))
        .expect("mode reply parses");
        assert_eq!(mode.mode.as_deref(), Some("high"));
        assert_eq!(mode.available_modes.len(), 2);
        assert_eq!(mode.available_modes[0].name.as_deref(), Some("Standard"));

        let effort: SessionEffortReply = serde_json::from_value(json!({
            "session_key": "tui:one",
            "effort": "high",
            "default": "medium",
            "options": ["low", "medium", "high"]
        }))
        .expect("effort reply parses");
        assert_eq!(effort.effort.as_deref(), Some("high"));
        assert_eq!(effort.default_effort.as_deref(), Some("medium"));
        assert_eq!(effort.options, ["low", "medium", "high"]);
    }
}

#[cfg(test)]
mod ext_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn agent_installation_accepts_null_method_and_operation_error() {
        let roster: ExtAgentRows = serde_json::from_value(json!({"rows": [
            {"name": "local", "installation": {
                "availability": "excluded", "reason": "unknown_preset",
                "method": null, "prepared": null, "operation": null
            }},
            {"name": "preset", "installation": {
                "availability": "auto", "method": "npx",
                "operation": {"state": "running", "phase": "install", "error_code": null}
            }}
        ]}))
        .unwrap();
        assert!(
            roster.rows[0]
                .installation
                .as_ref()
                .unwrap()
                .method
                .is_none()
        );
        let install = roster.rows[1].installation.as_ref().unwrap();
        assert_eq!(install.method.as_deref(), Some("npx"));
        assert!(install.operation.as_ref().unwrap().error_code.is_none());
    }

    #[test]
    fn parses_the_tool_and_server_rows() {
        let ext: ExtList = serde_json::from_value(json!({
            "skills": [{"name": "notes", "description": "takes notes"}],
            "plugins": [{"id": "p1", "display_name": "Plugin"}],
            "tools": [
                {"name": "exec", "description": "runs a command", "enabled": true},
                {"name": "web_search", "description": "searches", "enabled": true, "needs": {"setting": "search.api_key", "env": "SEARCH_KEY"}}
            ],
            "mcp": [
                {"name": "files", "transport": "stdio", "state": "connected", "connected": true, "tool_count": 12, "enabled": true, "auth": "none", "credentialed": true},
                {"name": "docs", "transport": "sse", "state": "auth_required", "connected": false, "tool_count": 0, "enabled": true, "auth_url": "https://example.test/auth", "error": "no credential"}
            ]
        }))
        .expect("the extension list parses");

        assert_eq!(ext.tools.len(), 2);
        assert_eq!(ext.tools[0].name, "exec");
        assert!(ext.tools[0].needs.is_none());
        let need = ext.tools[1].needs.as_ref().expect("the tool wants a key");
        assert_eq!(need.setting, "search.api_key");
        assert_eq!(need.env.as_deref(), Some("SEARCH_KEY"));

        assert_eq!(ext.mcp.len(), 2);
        assert_eq!(ext.mcp[0].state, "connected");
        assert_eq!(ext.mcp[0].tool_count, 12);
        assert_eq!(
            ext.mcp[1].auth_url.as_deref(),
            Some("https://example.test/auth")
        );
        assert_eq!(ext.mcp[1].error.as_deref(), Some("no credential"));
    }

    #[test]
    fn parses_the_agent_plugin_packages() {
        let list: AgentPluginList = serde_json::from_value(json!({
            "packages": [{
                "name": "docs-kit",
                "version": "1.0.0",
                "description": "Helpers for writing documentation",
                "source": "/home/user/agent-plugins/docs-kit",
                "skills": ["write-docs", "check-links"],
                "skills_imported": false,
                "problems": [],
                "mcp": {
                    "servers": [
                        {"name": "docs-kit__search", "state": "connected", "error": null},
                        {"name": "docs-kit__lint", "state": "error", "error": "npx exited with status 1"}
                    ],
                    "allowed": true,
                    "live": false,
                    "problems": []
                }
            }],
            "problems": [{"path": "/home/user/agent-plugins/missing", "reason": "no package here"}]
        }))
        .expect("the package list parses");

        assert_eq!(list.packages.len(), 1);
        let package = &list.packages[0];
        assert_eq!(package.name, "docs-kit");
        assert_eq!(package.skills.len(), 2);
        assert!(!package.skills_imported);
        assert!(package.mcp.allowed);
        assert!(!package.mcp.live);
        assert_eq!(package.mcp.servers.len(), 2);
        assert_eq!(package.mcp.servers[1].state, "error");
        assert_eq!(
            package.mcp.servers[1].error.as_deref(),
            Some("npx exited with status 1")
        );

        assert_eq!(list.problems.len(), 1);
        assert_eq!(list.problems[0].path, "/home/user/agent-plugins/missing");
    }

    #[test]
    fn parses_the_skill_detail() {
        let detail: SkillDetail = serde_json::from_value(json!({
            "info": {
                "name": "note-taking",
                "description": "Keep structured notes",
                "category": "local",
                "path": "/home/user/.raven/skills/note-taking",
                "body": "# note-taking\n\nKeep structured notes\n",
                "always": false,
                "hub": false,
                "files": []
            }
        }))
        .expect("the skill detail parses");
        assert_eq!(detail.info.name, "note-taking");
        assert_eq!(detail.info.category, "local");
        assert!(detail.info.body.starts_with("# note-taking"));
        assert!(!detail.info.hub);
    }

    #[test]
    fn an_empty_detail_still_parses() {
        let detail: SkillDetail =
            serde_json::from_value(json!({"info": {}})).expect("the skill detail parses");
        assert!(detail.info.name.is_empty());
        assert!(detail.info.body.is_empty());
    }

    #[test]
    fn a_package_without_its_optional_fields_still_parses() {
        let list: AgentPluginList = serde_json::from_value(json!({
            "packages": [{"name": "sql-tools"}]
        }))
        .expect("the package list parses");
        let package = &list.packages[0];
        assert_eq!(package.name, "sql-tools");
        assert!(package.version.is_empty());
        assert!(package.skills.is_empty());
        assert!(package.mcp.servers.is_empty());
        assert!(!package.mcp.allowed);
        assert!(list.problems.is_empty());
    }

    #[test]
    fn a_row_without_its_optional_fields_still_parses() {
        let ext: ExtList = serde_json::from_value(json!({
            "tools": [{"name": "exec", "description": "runs a command", "enabled": true}],
            "mcp": [{"name": "files", "transport": "stdio", "state": "disconnected", "connected": false, "tool_count": 0, "enabled": false}]
        }))
        .expect("the extension list parses");
        assert!(ext.tools[0].mcp_server.is_none());
        assert!(ext.tools[0].builtin.is_none());
        assert!(ext.mcp[0].auth_url.is_none());
    }

    #[test]
    fn a_memory_list_carries_the_next_page_when_the_store_offers_one() {
        let list: MemoryList = serde_json::from_value(json!({
            "items": [],
            "total": 0,
            "next_page": 3
        }))
        .expect("the memory list parses");
        assert_eq!(list.next_page, Some(3));
        let last: MemoryList = serde_json::from_value(json!({"items": [], "next_page": null}))
            .expect("a null next page parses");
        assert_eq!(last.next_page, None);
        let bare: MemoryList =
            serde_json::from_value(json!({"items": []})).expect("a missing next page parses");
        assert_eq!(bare.next_page, None);
    }
}

#[cfg(test)]
mod trajectory_protocol_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_list_page_carries_its_index_state_and_cursor() {
        let page: TrajectoryList = serde_json::from_value(json!({
            "epoch": "epoch-1",
            "snapshot_revision": 12,
            "entries": [{
                "entry_id": "entry-1",
                "revision": 3,
                "kind": "model_call",
                "span_name": "model.turn",
                "slot": "main",
                "trace_id": "trace-1",
                "span_id": "span-1",
                "parent_span_id": "span-0",
                "turn_span_id": "turn-1",
                "turn_number": 1,
                "origin": "assistant",
                "event_time": "2026-12-17T06:00:00Z",
                "operation_status": "ok",
                "status_evidence": ["span_error"],
                "failure_entry": false,
                "integrity": ["artifact_missing"],
                "meta": {"tool": "exec"}
            }],
            "next_cursor": "cursor-2",
            "complete": false,
            "index_state": {
                "phase": "scanning",
                "scanned_bytes": 1048576,
                "total_bytes": 4194304,
                "head_truncated": 2,
                "recovering_traces": 1,
                "unresolved_traces": 2,
                "unresolved_dropped": 3,
                "oversized_lines_dropped": 4,
                "preview_pending": 5,
                "failure": "disk read failed"
            }
        }))
        .expect("the trajectory list parses");
        assert_eq!(page.next_cursor.as_deref(), Some("cursor-2"));
        assert!(!page.complete);
        assert_eq!(page.index_state.phase, "scanning");
        assert_eq!(page.index_state.scanned_bytes, 1_048_576);
        assert_eq!(page.index_state.total_bytes, 4_194_304);
        assert_eq!(page.index_state.head_truncated, 2);
        assert_eq!(page.index_state.recovering_traces, 1);
        assert_eq!(page.index_state.unresolved_traces, 2);
        assert_eq!(page.index_state.unresolved_dropped, 3);
        assert_eq!(page.index_state.oversized_lines_dropped, 4);
        assert_eq!(page.index_state.preview_pending, 5);
        assert_eq!(
            page.index_state.failure.as_deref(),
            Some("disk read failed")
        );
        let entry = &page.entries[0];
        assert_eq!(entry.trace_id, "trace-1");
        assert_eq!(entry.span_id, "span-1");
        assert_eq!(entry.turn_span_id.as_deref(), Some("turn-1"));
        assert_eq!(entry.integrity, vec!["artifact_missing".to_owned()]);
        assert_eq!(entry.meta.get("tool"), Some(&json!("exec")));
    }

    #[test]
    fn a_block_reply_carries_its_renderer_and_integrity() {
        let reply: TrajectoryBlockReply = serde_json::from_value(json!({
            "entry_id": "entry-1",
            "entry_revision": 3,
            "epoch": "epoch-1",
            "block_id": "messages",
            "renderer": "items",
            "availability": "truncated",
            "reason": "artifact_truncated",
            "data": {"items": []},
            "next_cursor": "cursor-2",
            "total_items": 240,
            "integrity": ["artifact_truncated"],
            "truncated": true
        }))
        .expect("the block reply parses");
        assert_eq!(reply.renderer, "items");
        assert_eq!(reply.availability, "truncated");
        assert_eq!(reply.total_items, Some(240));
        assert_eq!(reply.integrity, vec!["artifact_truncated".to_owned()]);
        assert!(reply.truncated);
    }

    #[test]
    fn a_descriptor_names_the_operation_that_owns_it() {
        let detail: TrajectoryDetail = serde_json::from_value(json!({
            "entry_id": "entry-1",
            "entry_revision": 3,
            "epoch": "epoch-1",
            "kind": "tool_call",
            "span_name": "tool.run",
            "slot": "main",
            "operation_status": "error",
            "status_evidence": ["tool_error"],
            "failure_entry": false,
            "integrity": [],
            "notes": [],
            "revision_changed": true,
            "truncated": false,
            "blocks": [{
                "id": "relations",
                "renderer": "key_values",
                "availability": "available",
                "preview": [],
                "total_items": 3,
                "related_operation": "llm.call",
                "reason": null
            }]
        }))
        .expect("the trajectory detail parses");
        assert_eq!(detail.status_evidence, vec!["tool_error".to_owned()]);
        assert!(detail.revision_changed);
        assert_eq!(
            detail.blocks[0].related_operation.as_deref(),
            Some("llm.call")
        );
    }
    #[test]
    fn task_board_and_node_records_keep_the_fields_the_web_client_reads() {
        let reply: TaskBoardReply = serde_json::from_value(json!({
            "board": {
                "version": 2,
                "groups": [{
                    "id": "g1",
                    "title": "Cut the release",
                    "summary": "",
                    "status": "needs_you",
                    "created_at": 1,
                    "updated_at": 2,
                    "steps": [{
                        "id": "s1",
                        "turn_at": "2026-12-30T10:00:00Z",
                        "title": "Checked the release notes",
                        "summary": "Which fix?",
                        "questions": ["Which fix?"],
                        "tasks": [{"kind": "dag", "id": "run-1", "summary": "Release"}]
                    }]
                }],
                "unassigned": [{
                    "handle": "h1",
                    "summary": "Read the notes",
                    "turn_at": "2026-12-30T10:00:00Z",
                    "turn_id": "t1"
                }]
            },
            "lineage": {"run-2": "run-1"},
            "change_seq": 4,
            "updating": false
        }))
        .expect("the board reply parses");
        assert_eq!(
            reply.lineage.get("run-2").map(String::as_str),
            Some("run-1")
        );
        assert_eq!(reply.board.unassigned.len(), 1);
        assert_eq!(reply.board.unassigned[0].handle, "h1");
        assert_eq!(reply.board.unassigned[0].turn_id.as_deref(), Some("t1"));
        assert_eq!(reply.board.groups[0].steps[0].tasks[0].id, "run-1");

        let delta: TaskBoardDelta = serde_json::from_value(json!({
            "session_key": "s1",
            "change_seq": 5,
            "upserted_groups": [],
            "removed_groups": [],
            "unassigned": [],
            "lineage": {"run-3": "run-1"}
        }))
        .expect("the delta parses");
        assert_eq!(
            delta.lineage.unwrap().get("run-3").map(String::as_str),
            Some("run-1")
        );
        assert!(delta.unassigned.is_some());

        let list: TaskList = serde_json::from_value(json!({
            "tasks": [{
                "id": "run-1",
                "kind": "dag",
                "status": "failed",
                "replan": {"run_id": "run-2", "started": true, "carried": ["n1"]},
                "counts": {"total": 2, "completed": 1, "failed": 1, "not_executed": 0},
                "nodes": [{
                    "node_id": "n1",
                    "agent": "planner",
                    "status": "completed",
                    "depends_on": [],
                    "files": [{"path": "out.md", "op": "write", "add": 3, "del": 0, "size": 12}],
                    "selected_routes": ["a", "b"],
                    "tool_call_count": 2,
                    "tokens_in": 10,
                    "tokens_out": 20,
                    "reason": "when_false",
                    "when": "ok",
                    "route_evidence": "chose a",
                    "attempt_agents": ["planner", "planner"],
                    "has_output": true
                }]
            }]
        }))
        .expect("the task list parses");
        let row = &list.tasks[0];
        assert_eq!(
            row.replan.as_ref().and_then(|r| Some(r.run_id.as_str())),
            Some("run-2")
        );
        assert_eq!(row.counts.total, 2);
        let node = &row.nodes[0];
        assert_eq!(node.files[0].path, "out.md");
        assert_eq!(
            node.selected_routes.as_deref(),
            Some(&["a".to_owned(), "b".to_owned()][..])
        );
        assert_eq!(node.attempt_agents.as_ref().map(Vec::len), Some(2));
        assert_eq!(node.tool_call_count, Some(2));

        let context: SubagentContext = serde_json::from_value(json!({
            "id": "c1",
            "messages": [{
                "role": "assistant",
                "text": "done",
                "reasoning_content": "thinking",
                "tool_calls": [{"id": "t1", "name": "read", "arguments": "{}"}]
            }]
        }))
        .expect("the context parses");
        assert_eq!(context.messages[0].reasoning_content, "thinking");
        assert_eq!(context.messages[0].tool_calls[0].name, "read");

        let gone: SubagentContext = serde_json::from_value(json!({
            "id": "gone",
            "messages": [],
            "status": null,
            "agent": null,
            "label": null
        }))
        .expect("null string fields parse as empty");
        assert_eq!(
            (
                gone.status.as_str(),
                gone.agent.as_str(),
                gone.label.as_str()
            ),
            ("", "", "")
        );

        let detail: TrajectoryDetail = serde_json::from_value(json!({
            "session_key": "s1",
            "entry_id": "e1",
            "epoch": "ep",
            "kind": "tool_call",
            "span_name": "tool.run",
            "slot": "main",
            "operation_status": "ok",
            "status_evidence": [],
            "failure_entry": false,
            "integrity": [],
            "notes": [],
            "blocks": [],
            "revision_changed": false,
            "truncated": false
        }))
        .expect("the trajectory detail parses");
        assert_eq!(detail.session_key, "s1");
    }

    #[test]
    fn an_install_operation_keeps_its_identity_and_clock() {
        let reply: AgentInstallReply = serde_json::from_value(json!({
            "started": true,
            "installation": {
                "availability": "auto",
                "reason": "",
                "method": "npx",
                "candidate_version": "2.1.0",
                "prepared": false,
                "operation": {
                    "id": "op-1",
                    "state": "running",
                    "phase": "install",
                    "detail": "downloading",
                    "error_code": null,
                    "retryable": true,
                    "started_at_ms": 100,
                    "finished_at_ms": null
                }
            }
        }))
        .expect("the install reply parses");
        let op = reply
            .installation
            .and_then(|install| install.operation)
            .expect("the operation is kept");
        assert_eq!(op.id, "op-1");
        assert_eq!(op.started_at_ms, 100);
        assert_eq!(op.finished_at_ms, None);
    }
}
