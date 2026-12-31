//! Agent Hub helpers: preset families, test verdict text, named remedies,
//! model and effort selection, and confirmed transport upgrades.

use super::*;

/// The preset prefix whose unconfigured rows fold into one family card.
pub const AGENT_FAMILY_MIRASIM: &str = "mirasim";
/// A family below this many folded members is drawn as its members instead.
pub const AGENT_FAMILY_MIN: usize = 2;

/// The preset family a row belongs to, or `None` for a row of its own.
pub fn agent_family_of(row: &ExtAgentRow) -> Option<&'static str> {
    row.preset
        .as_deref()
        .filter(|preset| preset.starts_with("mirasim_"))
        .map(|_| AGENT_FAMILY_MIRASIM)
}

/// One cell of the agent list: a row of its own, or the card standing in for
/// a family's folded unconfigured members in one section.
#[derive(Clone)]
pub enum AgentGridEntry {
    Row(ExtAgentRow),
    Family {
        family: &'static str,
        section: &'static str,
        members: Vec<ExtAgentRow>,
    },
}

impl AgentGridEntry {
    pub fn section(&self) -> &'static str {
        match self {
            Self::Row(row) => agent_section(row),
            Self::Family { section, .. } => section,
        }
    }

    pub fn group(&self) -> &str {
        match self {
            Self::Row(row) => row.group.as_str(),
            Self::Family { members, .. } => {
                members.first().map(|row| row.group.as_str()).unwrap_or("")
            }
        }
    }
}

fn family_counts(rows: &[ExtAgentRow]) -> BTreeMap<(&'static str, &'static str), Vec<usize>> {
    let mut groups: BTreeMap<(&'static str, &'static str), Vec<usize>> = BTreeMap::new();
    for (index, row) in rows.iter().enumerate() {
        if row.configured {
            continue;
        }
        let Some(family) = agent_family_of(row) else {
            continue;
        };
        groups
            .entry((family, agent_section(row)))
            .or_default()
            .push(index);
    }
    groups
}

/// Fold unconfigured Mira presets into one family card per section when the
/// family has at least two members there. Configured rows never fold, and a
/// family with one visible member stays a row, so no agent is hidden twice.
pub fn agent_grid_entries(rows: &[ExtAgentRow]) -> Vec<AgentGridEntry> {
    let mut groups = family_counts(rows);
    groups.retain(|_, members| members.len() >= AGENT_FAMILY_MIN);
    let mut entries = Vec::new();
    let mut placed: BTreeSet<(&'static str, &'static str)> = BTreeSet::new();
    for row in rows {
        if !row.configured
            && let Some(family) = agent_family_of(row)
        {
            let key = (family, agent_section(row));
            if let Some(members) = groups.get(&key) {
                if placed.insert(key) {
                    entries.push(AgentGridEntry::Family {
                        family,
                        section: key.1,
                        members: members.iter().map(|index| rows[*index].clone()).collect(),
                    });
                }
                continue;
            }
        }
        entries.push(AgentGridEntry::Row(row.clone()));
    }
    entries
}

/// How long ago a remembered test ran, in the largest unit that is not zero.
pub fn agent_test_age(at_ms: Option<u64>, now_ms: u64) -> String {
    let Some(at_ms) = at_ms.filter(|ms| *ms > 0) else {
        return String::new();
    };
    let minutes = now_ms.saturating_sub(at_ms) / 60_000;
    if minutes < 1 {
        crate::i18n::localize("just now".into())
    } else if minutes < 60 {
        crate::i18n::fill("{n}m ago", &[("n", &minutes.to_string())])
    } else if minutes < 60 * 24 {
        crate::i18n::fill("{n}h ago", &[("n", &(minutes / 60).to_string())])
    } else {
        crate::i18n::fill("{n}d ago", &[("n", &(minutes / (60 * 24)).to_string())])
    }
}

pub fn agent_last_test_title(ok: bool, at_ms: Option<u64>, now_ms: u64) -> String {
    let ago = agent_test_age(at_ms, now_ms);
    match (ok, ago.is_empty()) {
        (true, false) => crate::i18n::fill("Last test passed {ago}", &[("ago", &ago)]),
        (true, true) => crate::i18n::tr("Last test passed"),
        (false, false) => crate::i18n::fill("Last test failed {ago}", &[("ago", &ago)]),
        (false, true) => crate::i18n::tr("Last test failed"),
    }
}

/// The one word for what went wrong, by the fix the server named.
pub fn remedy_why(kind: &str) -> &'static str {
    match kind {
        "sign_in" => "Needs sign-in",
        "setup" => "No provider yet",
        "api_key" => "API key rejected",
        "download" => "Download failed",
        "model" => "Model unavailable",
        "billing" => "Out of credit",
        "quota" => "Rate-limited",
        "network" => "Can't reach its provider",
        "silent" => "No reply in time",
        "upgrade" => "Version too old",
        "exited" => "Quit on start",
        "runtime" => "Node.js too old",
        "plan" => "Plan doesn't include it",
        "config" => "Config file broken",
        _ => "",
    }
}

/// The command a remedy asks the reader to run; an API key is typed in the
/// page rather than printed.
pub fn remedy_command<'a>(kind: &str, remedy: &'a Remedy) -> &'a str {
    if kind == "api_key" || remedy.command.is_empty() {
        ""
    } else {
        remedy.command.as_str()
    }
}

/// What to do about a refusal, in the reader's language: the button named is
/// the one the page offers beside the note.
pub fn remedy_lead(kind: &str, remedy: &Remedy, agent: &str, button: &str) -> String {
    let button = crate::i18n::localize(button.to_owned());
    let command = !remedy_command(kind, remedy).is_empty();
    let then = command && !remedy.then.is_empty();
    if matches!(kind, "sign_in" | "setup") && !command {
        return crate::i18n::shared_fill(
            "gui.agent.fix_sign_in_bare",
            &[("agent", agent), ("button", button.as_str())],
        );
    }
    if kind == "plan" {
        return crate::i18n::shared_fill(
            if command {
                "gui.agent.fix_plan"
            } else {
                "gui.agent.fix_plan_bare"
            },
            &[("button", button.as_str())],
        );
    }
    if kind == "runtime" && (remedy.needs.is_empty() || remedy.found.is_empty()) {
        return crate::i18n::shared_fill("gui.agent.fix_exited", &[("button", button.as_str())]);
    }
    let template = match kind {
        "sign_in" if command => "Run the command below to sign in, then press {button}.",
        "sign_in" => "Sign in to {agent} first, then press {button}.",
        "setup" if command && then => {
            "Set up a provider and key in the two steps below, then press {button}."
        }
        "setup" if command => "Run the command below to choose a provider, then press {button}.",
        "setup" => "Sign in to {agent} first, then press {button}.",
        "api_key" => "Enter a valid key, then press {button}.",
        "download" if command => {
            "It needs to be downloaded on first connect. Check your network or proxy, then press {button}; on a slow network, run the command below first (press Ctrl-C when it finishes downloading)."
        }
        "download" => {
            "It needs to be downloaded on first connect. Check your network or proxy, then press {button}; on a slow network, run this agent's launch command once in a terminal first (press Ctrl-C when it finishes downloading)."
        }
        "model" if command => "Pick another model in the steps below, then press {button}.",
        "model" => "Switch it to another model, then press {button}.",
        "billing" if command => {
            "Add credit with the provider, or switch models in the steps below, then press {button}."
        }
        "billing" => "Add credit with the provider, or switch models, then press {button}.",
        "quota" if command => {
            "Wait a bit, or switch models in the steps below, then press {button}."
        }
        "quota" => "Wait a bit, or switch models, then press {button}.",
        "network" if command => {
            "Check your network, proxy and provider address, then press {button}. The command below prints the cause."
        }
        "network" => "Check your network, proxy and provider address, then press {button}.",
        "silent" if command => "Run the command below to see why, then press {button}.",
        "silent" => {
            "It usually means its provider is refusing requests. Check the account and quota, then press {button}."
        }
        "upgrade" if command => "Run the command below to upgrade, then press {button}.",
        "upgrade" => "Upgrade it to the latest release, then press {button}.",
        "runtime" if command => {
            "It needs Node.js {needs} or newer (this machine has {found}). Upgrade Node.js, then press {button}."
        }
        "runtime" => {
            "It needs Node.js {needs} or newer (this machine has {found}). Install it from nodejs.org, then press {button}."
        }
        "plan" if command => "Get a plan that includes it, then press {button}.",
        "plan" => "Get a plan that includes it, then press {button}.",
        "config" if command => {
            "Run the command below to see what's wrong, fix it, then press {button}."
        }
        "config" => "Fix its config file, then press {button}.",
        _ => "Expand the original error below to see why, then press {button}.",
    };
    crate::i18n::fill(
        template,
        &[
            ("agent", agent),
            ("button", button.as_str()),
            ("needs", remedy.needs.as_str()),
            ("found", remedy.found.as_str()),
        ],
    )
}

/// The press a row with a failed test names in its fix note, and offers when
/// it can be pressed from that note. A connected row retests; an unauthorized
/// one tests; an off preset connects, which tests it anyway.
pub fn agent_test_press_label(agent: &ExtAgentRow) -> &'static str {
    if agent.builtin {
        return "";
    }
    let section = agent_section(agent);
    let stage = agent_stage(agent);
    if section == "on" {
        return "Test again";
    }
    if section == "missing" || matches!(stage, "install" | "stale" | "building") {
        return "";
    }
    if stage == "unauthorized" {
        return "Test";
    }
    if matches!(stage, "add" | "off") {
        return "Connect";
    }
    ""
}

/// Which write a refusal refused, which decides the row's word when no fix
/// is named and the press a fix note names.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum AgentFailureKind {
    Connect,
    Disconnect,
    Save,
    Other,
}

impl AgentFailureKind {
    pub fn action(self) -> &'static str {
        match self {
            Self::Connect => "Connect",
            Self::Disconnect => "Disconnect",
            Self::Save => "Save",
            Self::Other => "Retry",
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Connect => "Could not connect",
            Self::Disconnect => "Not disconnected",
            Self::Save => "Not saved",
            Self::Other => "That did not work",
        }
    }
}

/// A write the server refused, held on the row: the server's sentence and the
/// fix it named, when it named one.
#[derive(Clone)]
pub struct AgentFailure {
    pub kind: AgentFailureKind,
    pub detail: String,
    pub remedy: Option<Remedy>,
}

/// The last write on one row, so a refusal's Retry repeats what was asked.
#[derive(Clone)]
pub enum AgentRetry {
    Connect {
        name: String,
        preset: String,
        model: Option<String>,
        description: String,
        api_key: String,
        machine: String,
        remote_cwd: String,
    },
    Toggle {
        name: String,
        enabled: bool,
    },
    Model {
        name: String,
        model: Option<String>,
        provider: Option<String>,
    },
    Effort {
        name: String,
        effort: Option<String>,
    },
    Migrate(AgentUpgrade),
    Install {
        name: String,
    },
    Test {
        name: String,
        source: String,
    },
}

impl State {
    /// The family's unconfigured members, in the list's own order.
    pub fn agent_family_members(&self, family: &str) -> Vec<ExtAgentRow> {
        let mut members: Vec<ExtAgentRow> = self
            .extagents_rows
            .as_deref()
            .unwrap_or(&[])
            .iter()
            .filter(|row| {
                !row.configured && agent_family_of(row).is_some_and(|name| name == family)
            })
            .cloned()
            .collect();
        members.sort_by_key(|row| !agent_is_own(row));
        members
    }

    /// Whether the family still has a card to stand for it in some section.
    pub fn agent_family_folded(&self, family: &str) -> bool {
        let rows = self.extagents_rows.as_deref().unwrap_or(&[]);
        family_counts(rows)
            .iter()
            .any(|((name, _), members)| *name == family && members.len() >= AGENT_FAMILY_MIN)
    }

    pub fn open_agent_family(&mut self, family: &str) {
        self.agent_model_open = false;
        self.agent_model_query = TextEdit::new("");
        self.agent_model_provider = None;
        self.agent_family_model = None;
        self.agent_form = None;
        self.agent_selected = None;
        self.channel_selected = None;
        self.machine_selected = None;
        self.machine_form = None;
        self.machine_connect = None;
        self.reset_machine_connect_form();
        self.agent_family_selected = Some(family.to_owned());
    }

    /// Connect one unconfigured preset straight from the family picker.
    pub fn connect_agent_member(&mut self, name: &str) {
        let Some(row) = self.agent_row(name).cloned() else {
            return;
        };
        if row.configured
            || row.builtin
            || row.vendored
            || row.needs_auth
            || row.kind == "openai"
            || matches!(agent_stage(&row), "stale" | "unauthorized")
        {
            return;
        }
        self.connect_agent_row(name);
    }
}

impl State {
    pub fn agent_row(&self, name: &str) -> Option<&ExtAgentRow> {
        self.extagents_rows
            .as_ref()?
            .iter()
            .find(|row| row.name == name)
    }

    pub fn agent_model<'a>(&'a self, row: &'a ExtAgentRow) -> Option<&'a str> {
        if agent_stage(row) == "add" {
            self.agent_form
                .as_ref()
                .filter(|form| form.name == row.name)
                .and_then(|form| form.model.as_deref())
                .filter(|value| row.model_choices.iter().any(|c| c.value == *value))
        } else {
            row.model.as_deref()
        }
    }

    pub(super) fn write_agent_with_retry(
        &mut self,
        name: &str,
        action: Action,
        note: &str,
        retry: AgentRetry,
    ) {
        if self.agent_busy.is_none() && self.dispatch(action) {
            self.agent_busy = Some(name.into());
            self.agent_busy_note = Some(note.into());
            self.agent_failed.remove(name);
            self.agent_retry.insert(name.to_owned(), retry);
        }
    }

    pub fn set_agent_model(&mut self, name: &str, model: Option<String>) {
        self.pick_agent_model(name, model, None);
    }

    pub fn pick_agent_model(
        &mut self,
        name: &str,
        model: Option<String>,
        provider: Option<String>,
    ) {
        if self.agent_busy.is_some() || self.agent_menu_pending.contains(name) {
            return;
        }
        if let Some(row) = self.agent_row(name) {
            if row.model_source == "fixed" || matches!(agent_stage(row), "unauthorized" | "stale") {
                return;
            }
            if !agent_has_entry(row) {
                if let Some(model) = model {
                    self.agent_picked.insert(name.to_owned(), model);
                } else {
                    self.agent_picked.remove(name);
                }
                if let Some(form) = &mut self.agent_form
                    && form.name == name
                {
                    form.model = self.agent_picked.get(name).cloned();
                }
                return;
            }
        }
        self.write_agent_with_retry(
            name,
            Action::SetAgentModel {
                name: name.into(),
                model: model.clone(),
                provider: provider.clone(),
            },
            "Testing.",
            AgentRetry::Model {
                name: name.into(),
                model,
                provider,
            },
        );
    }

    /// Pick a model for an unconfigured member in the family picker.
    pub fn pick_family_model(&mut self, name: &str, model: Option<String>) {
        match model {
            Some(model) if !model.is_empty() => {
                self.agent_picked.insert(name.to_owned(), model);
            }
            _ => {
                self.agent_picked.remove(name);
            }
        }
    }

    pub fn toggle_family_model(&mut self, name: &str) {
        self.agent_model_query = TextEdit::new("");
        self.agent_model_provider = None;
        if self.agent_family_model.as_deref() == Some(name) {
            self.agent_family_model = None;
        } else {
            self.agent_family_model = Some(name.to_owned());
            self.refresh_agent_models_for(name, false);
        }
    }

    pub fn set_agent_effort(&mut self, name: &str, effort: Option<String>) {
        let Some(row) = self.agent_row(name) else {
            return;
        };
        if !agent_has_entry(row)
            || matches!(agent_stage(row), "stale" | "unauthorized")
            || self.agent_menu_pending.contains(name)
            || row.effort == effort
            || effort.as_ref().is_some_and(|value| {
                value.is_empty() || !row.effort_choices.iter().any(|c| c.value == *value)
            })
        {
            return;
        }
        self.write_agent_with_retry(
            name,
            Action::SetAgentEffort {
                name: name.into(),
                effort: effort.clone(),
            },
            "Testing.",
            AgentRetry::Effort {
                name: name.into(),
                effort,
            },
        );
    }

    pub fn ask_agent_migrate(&mut self, upgrade: AgentUpgrade) {
        let title = shared_say("gui.agent.migrate_do", "Switch transport");
        let to = agent_kind_label(&upgrade.to);
        let body = crate::i18n::shared_fill(
            "gui.agent.migrate_body",
            &[("name", upgrade.name.as_str()), ("to", to.as_str())],
        );
        self.ask_app_confirm(
            title.clone(),
            body,
            title,
            AppConfirmAction::MigrateAgent(upgrade),
        );
    }

    pub fn ask_agent_upgrade(&mut self) {
        if let Some(upgrade) = self
            .agent_selected
            .as_deref()
            .and_then(|name| self.agent_row(name))
            .and_then(AgentUpgrade::from_row)
        {
            self.ask_agent_migrate(upgrade);
        }
    }
}

/// The line a row without a sheet shows under its name: its verdict word and,
/// when there is one, what to do about it -- the same sentence the web row
/// draws with the command called out.
pub fn agent_row_say(state: &State, row: &ExtAgentRow) -> Option<(String, String)> {
    let shown = agent_shown(state, row);
    if shown == AgentShown::Pending {
        return Some((agent_pending_label(state, row), String::new()));
    }
    let verdict = agent_verdict(state, row, shown, false)?;
    if verdict.quiet || verdict.busy {
        return None;
    }
    let kind = verdict
        .remedy
        .as_ref()
        .and_then(|remedy| remedy.known_kind());
    let command = match (kind, verdict.remedy.as_ref()) {
        (Some(kind), Some(remedy)) if kind != "api_key" && kind != "download" => {
            remedy_command(kind, remedy).to_owned()
        }
        _ => String::new(),
    };
    let why = if !command.is_empty() {
        let then = verdict
            .remedy
            .as_ref()
            .map(|remedy| remedy.then.as_str())
            .unwrap_or("");
        let key = if kind == Some("plan") {
            "gui.agent.row_open"
        } else if !then.is_empty() {
            "gui.agent.row_run_then"
        } else if matches!(kind, Some("network" | "silent" | "config")) {
            "gui.agent.row_run_diagnose"
        } else {
            "gui.agent.row_run"
        };
        shared_say_fill(
            key,
            "",
            &[
                ("why", verdict.why.as_str()),
                ("command", command.as_str()),
                ("then", then),
                ("button", verdict.act.as_str()),
            ],
        )
    } else if kind == Some("download") {
        shared_say_fill(
            "gui.agent.row_download",
            "",
            &[("button", verdict.act.as_str())],
        )
    } else {
        verdict.why.clone()
    };
    Some((verdict.label, why))
}

/// One catalogue entry: what a row is in a sentence, who makes it, and how it
/// is installed when this machine does not have it.
pub struct AgentCatalogueEntry {
    pub short: &'static str,
    pub by: Option<&'static str>,
    pub brand: Option<&'static str>,
    pub site: Option<&'static str>,
    pub cmd: Option<&'static str>,
    pub note: Option<&'static str>,
    pub sign_in_note: Option<&'static str>,
}

const OWN_BY: &str = "gui.agent.by_raven";
const MIRASIM_SHORT: &str = "gui.agent.short_mirasim";
const MIRASIM_SITE: &str = "mira.pro/download";
const NODE_SITE: &str = "nodejs.org";

const INSTALL_PRESETS: &[&str] = &[
    "claude_code",
    "codex",
    "opencode",
    "hermes",
    "openclaw",
    "minimax_code",
    "dsh",
    "antigravity",
    "github_copilot",
    "qwen_code",
    "codebuddy",
    "qoder",
    "grok",
    "kimi_code",
    "kiro",
    "pi",
];

fn catalogue_named(key: &str) -> Option<AgentCatalogueEntry> {
    let entry = match key {
        "Raven" => AgentCatalogueEntry {
            short: "gui.agent.short_raven",
            by: Some(OWN_BY),
            brand: None,
            site: None,
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "Raven-Code" => AgentCatalogueEntry {
            short: "gui.agent.short_raven_code",
            by: Some(OWN_BY),
            brand: None,
            site: None,
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "Raven-Design" => AgentCatalogueEntry {
            short: "gui.agent.short_raven_design",
            by: Some(OWN_BY),
            brand: None,
            site: None,
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "Raven-Research" => AgentCatalogueEntry {
            short: "gui.agent.short_raven_research",
            by: Some(OWN_BY),
            brand: None,
            site: None,
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "Raven-Oncall" => AgentCatalogueEntry {
            short: "gui.agent.short_raven_oncall",
            by: Some(OWN_BY),
            brand: None,
            site: None,
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "claude_code" => AgentCatalogueEntry {
            short: "gui.agent.short_claude_code",
            by: None,
            brand: Some("Anthropic"),
            site: Some("claude.com/product/claude-code"),
            cmd: Some("npm install -g @anthropic-ai/claude-code"),
            note: None,
            sign_in_note: None,
        },
        "codex" => AgentCatalogueEntry {
            short: "gui.agent.short_codex",
            by: None,
            brand: Some("OpenAI"),
            site: Some("openai.com/codex"),
            cmd: Some("npm install -g @openai/codex"),
            note: None,
            sign_in_note: None,
        },
        "opencode" => AgentCatalogueEntry {
            short: "gui.agent.short_opencode",
            by: Some("gui.agent.by_oss"),
            brand: None,
            site: Some("opencode.ai"),
            cmd: Some("curl -fsSL https://opencode.ai/install | bash"),
            note: None,
            sign_in_note: None,
        },
        "hermes" => AgentCatalogueEntry {
            short: "gui.agent.short_hermes",
            by: None,
            brand: Some("Nous Research"),
            site: Some("hermes-agent.nousresearch.com"),
            cmd: Some("curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash"),
            note: None,
            sign_in_note: None,
        },
        "openclaw" => AgentCatalogueEntry {
            short: "gui.agent.short_openclaw",
            by: None,
            brand: Some("OpenClaw"),
            site: Some("openclaw.ai"),
            cmd: Some("curl -fsSL https://openclaw.ai/install.sh | bash"),
            note: None,
            sign_in_note: None,
        },
        "mirothinker" => AgentCatalogueEntry {
            short: "gui.agent.short_mirothinker",
            by: None,
            brand: Some("MiroMind"),
            site: Some("platform.miromind.ai"),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "antigravity" => AgentCatalogueEntry {
            short: "gui.agent.short_antigravity",
            by: None,
            brand: Some("Google"),
            site: None,
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "github_copilot" => AgentCatalogueEntry {
            short: "gui.agent.short_github_copilot",
            by: None,
            brand: Some("GitHub"),
            site: Some("github.com/features/copilot/cli"),
            cmd: Some("npm install -g @github/copilot"),
            note: None,
            sign_in_note: None,
        },
        "qwen_code" => AgentCatalogueEntry {
            short: "gui.agent.short_qwen_code",
            by: Some("gui.agent.by_qwen_code"),
            brand: None,
            site: Some("github.com/QwenLM/qwen-code"),
            cmd: Some("npm install -g @qwen-code/qwen-code"),
            note: None,
            sign_in_note: None,
        },
        "codebuddy" => AgentCatalogueEntry {
            short: "gui.agent.short_codebuddy",
            by: Some("gui.agent.by_codebuddy"),
            brand: None,
            site: Some("www.codebuddy.ai"),
            cmd: Some("npm install -g @tencent-ai/codebuddy-code"),
            note: None,
            sign_in_note: None,
        },
        "qoder" => AgentCatalogueEntry {
            short: "gui.agent.short_qoder",
            by: Some("gui.agent.by_qoder"),
            brand: None,
            site: Some("qoder.com"),
            cmd: Some("curl -fsSL https://qoder.com/install | bash"),
            note: None,
            sign_in_note: None,
        },
        "grok" => AgentCatalogueEntry {
            short: "gui.agent.short_grok",
            by: None,
            brand: Some("xAI"),
            site: Some("x.ai"),
            cmd: Some("npm i -g @xai-official/grok"),
            note: None,
            sign_in_note: None,
        },
        "kimi_code" => AgentCatalogueEntry {
            short: "gui.agent.short_kimi_code",
            by: Some("gui.agent.by_kimi_code"),
            brand: None,
            site: Some("kimi.com/code"),
            cmd: Some("curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash"),
            note: None,
            sign_in_note: None,
        },
        "minimax_code" => AgentCatalogueEntry {
            short: "gui.agent.short_minimax_code",
            by: None,
            brand: Some("MiniMax"),
            site: Some("minimax.io"),
            cmd: Some(
                "npm install -g @minimax-ai/code --allow-scripts=@minimax-ai/code,better-sqlite3",
            ),
            note: Some("gui.agent.minimax_cli_note"),
            sign_in_note: Some("gui.agent.minimax_sign_in_note"),
        },
        "pi" => AgentCatalogueEntry {
            short: "gui.agent.short_pi",
            by: None,
            brand: Some("Pi"),
            site: Some("pi.dev"),
            cmd: Some("npm install -g @earendil-works/pi-coding-agent"),
            note: None,
            sign_in_note: None,
        },
        "dsh" => AgentCatalogueEntry {
            short: "gui.agent.short_dsh",
            by: None,
            brand: Some("DeepSeek"),
            site: Some("github.com/deepseek-ai/deepseek-harness"),
            cmd: Some("npm install -g @deepseek-ai/dsh"),
            note: None,
            sign_in_note: None,
        },
        "mirasim_claude" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("Anthropic"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_codex" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("OpenAI"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_kimi" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: Some("gui.agent.by_kimi_code"),
            brand: None,
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_antigravity" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("Google"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_qwen" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: Some("gui.agent.by_qwen_code"),
            brand: None,
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_grok" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("xAI"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_dsh" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("DeepSeek"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_pi" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("Pi"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_zcode" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("Z.ai"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_minimax" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: None,
            brand: Some("MiniMax"),
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        "mirasim_opencode" => AgentCatalogueEntry {
            short: MIRASIM_SHORT,
            by: Some("gui.agent.by_oss"),
            brand: None,
            site: Some(MIRASIM_SITE),
            cmd: None,
            note: None,
            sign_in_note: None,
        },
        _ => return None,
    };
    Some(entry)
}

/// The catalogue entry for a row: by preset first, then by name, and any
/// `mirasim_` preset not listed above still runs through Mira.
pub fn agent_catalogue(row: &ExtAgentRow) -> Option<AgentCatalogueEntry> {
    if row.builtin {
        return catalogue_named("Raven");
    }
    if let Some(preset) = row.preset.as_deref() {
        if let Some(entry) = catalogue_named(preset) {
            return Some(entry);
        }
        if preset.starts_with("mirasim_") {
            return Some(AgentCatalogueEntry {
                short: MIRASIM_SHORT,
                by: None,
                brand: None,
                site: Some(MIRASIM_SITE),
                cmd: None,
                note: None,
                sign_in_note: None,
            });
        }
    }
    catalogue_named(row.name.as_str())
}

fn shared_say(key: &str, fallback: &str) -> String {
    crate::i18n::shared(key).unwrap_or_else(|| fallback.to_owned())
}

fn shared_say_fill(key: &str, fallback: &str, args: &[(&str, &str)]) -> String {
    if crate::i18n::shared(key).is_none() {
        return fallback.to_owned();
    }
    crate::i18n::shared_fill(key, args)
}

/// One of Raven's own, whichever way this install registered it.
pub fn agent_is_own(row: &ExtAgentRow) -> bool {
    row.own
        || row.builtin
        || row.vendored
        || agent_catalogue(row).is_some_and(|entry| entry.by == Some(OWN_BY))
}

/// The one-line summary under the agent's name, or empty when the catalogue
/// has nothing to say about it.
pub fn agent_short(row: &ExtAgentRow) -> String {
    agent_catalogue(row)
        .map(|entry| shared_say(entry.short, ""))
        .unwrap_or_default()
}

/// Who makes the agent, or the empty string for a row nobody catalogued.
pub fn agent_by(row: &ExtAgentRow) -> String {
    let Some(entry) = agent_catalogue(row) else {
        return if agent_is_own(row) {
            shared_say(OWN_BY, "Built into Raven")
        } else {
            String::new()
        };
    };
    if let Some(by) = entry.by {
        shared_say(by, "")
    } else {
        entry.brand.unwrap_or("").to_owned()
    }
}

/// Where an absent agent comes from: a command to paste and a site to visit,
/// or Node.js when what is missing is `npx`.
pub struct AgentInstallSource {
    pub site: Option<&'static str>,
    pub cmd: Option<&'static str>,
    pub node: bool,
    pub note: Option<&'static str>,
}

pub fn agent_install_of(row: &ExtAgentRow) -> AgentInstallSource {
    if row.probe_missing.as_deref() == Some("npx") {
        return AgentInstallSource {
            site: Some(NODE_SITE),
            cmd: None,
            node: true,
            note: None,
        };
    }
    let entry = agent_catalogue(row);
    AgentInstallSource {
        site: entry.as_ref().and_then(|entry| entry.site),
        cmd: entry.as_ref().and_then(|entry| entry.cmd),
        node: false,
        note: entry.as_ref().and_then(|entry| entry.note),
    }
}

pub fn agent_sign_in_note(row: &ExtAgentRow) -> String {
    agent_catalogue(row)
        .and_then(|entry| entry.sign_in_note)
        .map(|key| shared_say(key, ""))
        .unwrap_or_default()
}

pub fn agent_kind_label(kind: &str) -> String {
    let key = match kind {
        "builtin" => "gui.agent.kind_builtin",
        "acp" => "gui.agent.kind_acp",
        "openai" => "gui.agent.kind_openai",
        "cli" => "gui.agent.kind_cli",
        _ => {
            return if kind.is_empty() {
                shared_say("gui.deleg.d_agent", "Subagent")
            } else {
                kind.to_owned()
            };
        }
    };
    shared_say(key, kind)
}

/// Whether this row has an entry of its own to write to.
pub fn agent_has_entry(row: &ExtAgentRow) -> bool {
    row.configured || row.builtin || row.vendored
}

/// Whether an installation is offered for this row here, independent of the
/// connection health.
pub fn agent_local_installation(row: &ExtAgentRow) -> bool {
    let some_preset = row
        .preset
        .as_deref()
        .is_some_and(|preset| INSTALL_PRESETS.contains(&preset));
    some_preset
        && row.machine.is_none()
        && !row.builtin
        && !row.vendored
        && !agent_is_own(row)
        && agent_family_of(row).is_none()
        && matches!(row.kind.as_str(), "cli" | "acp")
        && row
            .installation
            .as_ref()
            .is_some_and(|installation| installation.availability != "excluded")
}

pub fn agent_installation_running(row: &ExtAgentRow) -> bool {
    agent_local_installation(row)
        && row
            .installation
            .as_ref()
            .and_then(|installation| installation.operation.as_ref())
            .is_some_and(|operation| matches!(operation.state.as_str(), "queued" | "running"))
}

fn agent_installation_refusal(row: &ExtAgentRow) -> bool {
    let Some(installation) = &row.installation else {
        return false;
    };
    installation.prepared.is_none()
        && installation
            .operation
            .as_ref()
            .is_some_and(|operation| operation.state == "failed")
        && installation
            .operation
            .as_ref()
            .and_then(|operation| operation.error_code.as_deref())
            .is_some_and(|code| {
                matches!(
                    code,
                    "existing_installation" | "version_conflict" | "path_unreachable"
                )
            })
}

fn agent_installation_unknown(row: &ExtAgentRow) -> bool {
    let Some(installation) = &row.installation else {
        return false;
    };
    installation.prepared.is_none()
        && installation
            .operation
            .as_ref()
            .is_some_and(|operation| operation.state == "succeeded")
        && matches!(row.probe_status.as_str(), "ready" | "attention")
}

/// Whether the installer may put this agent on this computer now.
pub fn agent_can_install(agent: &ExtAgentRow) -> bool {
    let Some(installation) = &agent.installation else {
        return false;
    };
    agent_local_installation(agent)
        && installation.availability == "auto"
        && installation.prepared != Some(true)
        && !agent_installation_running(agent)
        && !agent_installation_unknown(agent)
        && (!(agent.configured || agent.enabled)
            || installation.prepared == Some(false)
            || agent.probe_status == "missing")
        && (installation.method.as_deref() == Some("npx")
            || agent.preset.as_deref() == Some("pi")
            || installation.prepared == Some(false)
            || agent.probe_status == "missing")
        && (installation
            .operation
            .as_ref()
            .is_none_or(|operation| operation.state != "failed")
            || installation
                .operation
                .as_ref()
                .is_some_and(|operation| operation.retryable)
            || (agent_installation_refusal(agent) && agent.probe_status == "missing"))
}

pub struct AgentInstallView {
    pub busy: bool,
    pub action: bool,
    pub label: String,
    pub detail: String,
    pub raw: String,
    pub failed: bool,
}

pub fn agent_installation_view(state: &State, row: &ExtAgentRow) -> Option<AgentInstallView> {
    if !agent_local_installation(row) {
        return None;
    }
    let operation = row
        .installation
        .as_ref()
        .and_then(|installation| installation.operation.as_ref());
    let error = state
        .agent_install_errors
        .get(row.name.as_str())
        .cloned()
        .unwrap_or_default();
    let installing_busy = state.agent_busy.as_deref() == Some(row.name.as_str())
        && state
            .agent_busy_note
            .as_deref()
            .is_some_and(|note| note.starts_with("Installing"));
    let busy = installing_busy || agent_installation_running(row);
    let action = busy || agent_can_install(row);
    let connection_state = row.configured
        || row.enabled
        || row.test_running
        || row.last_test_ok.is_some()
        || state.agent_busy.as_deref() == Some(row.name.as_str())
        || state.agent_failed.contains_key(row.name.as_str())
        || agent_testing(state, row);
    let failed = !busy
        && (action || (!connection_state && !agent_installation_refusal(row)))
        && (!error.is_empty() || operation.is_some_and(|operation| operation.state == "failed"));
    let label = if busy {
        if operation.is_some_and(|operation| operation.state == "queued") {
            shared_say("gui.ws.agent_que", "Queued")
        } else {
            shared_say("gui.agent.installing", "Installing...")
        }
    } else if failed {
        shared_say("gui.fail", "failed")
    } else if operation.is_some_and(|operation| operation.state == "succeeded")
        && row
            .installation
            .as_ref()
            .and_then(|installation| installation.prepared)
            == Some(true)
        && !connection_state
    {
        shared_say("gui.plug.installed_title", "Installed")
    } else {
        String::new()
    };
    let detail = if failed
        && error.is_empty()
        && operation.and_then(|operation| operation.error_code.as_deref())
            == Some("npm_upgrade_required")
    {
        shared_say(
            "gui.agent.npm_upgrade_required",
            "Upgrade npm to 11.16.0 or later, then retry.",
        )
    } else {
        String::new()
    };
    let raw = if !error.is_empty() {
        error
    } else {
        operation
            .map(|operation| operation.detail.clone())
            .unwrap_or_default()
    };
    Some(AgentInstallView {
        busy,
        action,
        label,
        detail,
        raw,
        failed,
    })
}

pub fn agent_route_no_picture(row: &ExtAgentRow) -> bool {
    row.routes
        .iter()
        .any(|route| route.image_search_ready == Some(false))
}

/// What a row's model menu may offer: the host's text models for the built-in
/// row, the agent's own advertised choices for an acp row, nothing for a fixed
/// row or a server that predates the model field.
pub fn agent_model_menu(row: &ExtAgentRow) -> bool {
    !row.model_source.is_empty()
}

/// Whether a row's model is chosen by the agent itself and has no menu.
pub fn agent_model_menuless(state: &State, row: &ExtAgentRow) -> bool {
    if row.model_source == "fixed" {
        return true;
    }
    if row.model_source == "agent" {
        let choices = row
            .model_choices
            .iter()
            .filter(|choice| !choice.value.is_empty())
            .count();
        let _ = state;
        return choices == 0;
    }
    false
}

/// The set model as the pill shows it: id, where it comes from, and the
/// provider key a picker ticks.
pub struct AgentShownModel {
    pub id: String,
    pub by: String,
    pub provider: String,
}

fn slug_of(name: &str) -> String {
    name.to_lowercase().replace('-', "_")
}

pub fn agent_shown_model(
    state: &State,
    row: &ExtAgentRow,
    model: Option<&str>,
) -> Option<AgentShownModel> {
    let model = model.filter(|model| !model.is_empty())?;
    if row.model_source == "agent" {
        if let Some(hit) = row
            .model_choices
            .iter()
            .find(|choice| choice.value == model)
        {
            return Some(AgentShownModel {
                id: if hit.name.is_empty() {
                    hit.value.clone()
                } else {
                    hit.name.clone()
                },
                by: hit.group.clone(),
                provider: if hit.group.is_empty() {
                    row.name.clone()
                } else {
                    hit.group.clone()
                },
            });
        }
        if !agent_is_own(row) || !model.contains('/') {
            return Some(AgentShownModel {
                id: model.to_owned(),
                by: String::new(),
                provider: row.name.clone(),
            });
        }
    }
    let cut = model.find('/');
    let (id, head) = match cut {
        Some(index) if index > 0 => (&model[index + 1..], &model[..index]),
        _ => (model, ""),
    };
    let known = role_providers(state, "chat")
        .into_iter()
        .find(|provider| slug_of(&provider.slug) == slug_of(head));
    let (by, provider) = match known {
        Some(provider) => (provider.name.clone(), provider.slug.clone()),
        None => (head.to_owned(), head.to_owned()),
    };
    Some(AgentShownModel {
        id: id.to_owned(),
        by,
        provider,
    })
}

/// How many reasoning effort rungs fit a segmented control: more than four
/// offered rungs, a long rung, a rung called default, or a stored rung the
/// menu no longer offers all read better as a list.
pub fn agent_effort_rungs(row: &ExtAgentRow) -> Option<Vec<(String, String)>> {
    let own = shared_say("gui.agent.effort_default_short", "Default");
    let choices: Vec<(String, String)> = row
        .effort_choices
        .iter()
        .filter(|choice| !choice.value.is_empty())
        .map(|choice| {
            (
                choice.value.clone(),
                if choice.name.is_empty() {
                    choice.value.clone()
                } else {
                    choice.name.clone()
                },
            )
        })
        .collect();
    if choices.len() > 4 {
        return None;
    }
    if let Some(effort) = row.effort.as_deref()
        && !effort.is_empty()
        && !choices.iter().any(|(value, _)| value == effort)
    {
        return None;
    }
    let clash = |word: &str| {
        let word = word.trim().to_lowercase();
        word == "default" || word == own.to_lowercase()
    };
    if choices
        .iter()
        .any(|(value, label)| label.chars().count() > 12 || clash(label) || clash(value))
    {
        return None;
    }
    let mut rungs = vec![(String::new(), own)];
    rungs.extend(choices);
    Some(rungs)
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum AgentShown {
    Pending,
    Failed,
    Missing,
    On,
    Off,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum AgentTone {
    Busy,
    Bad,
    Warn,
    Good,
    None,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum AgentHealthFrom {
    Write,
    Test,
}

pub struct AgentHealth {
    pub tone: AgentTone,
    pub label: String,
    pub from: Option<AgentHealthFrom>,
}

pub fn agent_testing(state: &State, row: &ExtAgentRow) -> bool {
    (state.agent_busy.as_deref() == Some(row.name.as_str()) && state.agent_test.is_some())
        || row.test_running
}

pub fn agent_pending(state: &State, row: &ExtAgentRow) -> bool {
    let busy = state.agent_busy.as_deref() == Some(row.name.as_str());
    if !busy || state.agent_test.is_some() {
        return false;
    }
    let note = state.agent_busy_note.as_deref().unwrap_or("");
    !(note.starts_with("Installing")
        || note.starts_with("Checking")
        || note.starts_with("Stopping"))
}

pub fn agent_shown(state: &State, row: &ExtAgentRow) -> AgentShown {
    if agent_pending(state, row) {
        return AgentShown::Pending;
    }
    if state.agent_failed.contains_key(row.name.as_str()) {
        return AgentShown::Failed;
    }
    match agent_section(row) {
        "missing" => AgentShown::Missing,
        "on" => AgentShown::On,
        _ => AgentShown::Off,
    }
}

pub fn agent_pending_label(state: &State, _row: &ExtAgentRow) -> String {
    let note = state.agent_busy_note.as_deref().unwrap_or("");
    if note.starts_with("Disconnecting") {
        shared_say("gui.agent.disconnecting", "Disconnecting")
    } else if note.starts_with("Testing")
        || note.starts_with("Connecting")
        || note.starts_with("Upgrading")
    {
        shared_say("gui.agent.testing", "Testing")
    } else {
        shared_say("gui.agent.setup_connecting", "Connecting")
    }
}

pub fn agent_refused_write(failure: &AgentFailure) -> &'static str {
    match failure.kind {
        AgentFailureKind::Disconnect => "disconnect",
        AgentFailureKind::Save => "save",
        _ => "connect",
    }
}

pub fn agent_refused_label(failure: &AgentFailure) -> String {
    match agent_refused_write(failure) {
        "save" => shared_say("gui.agent.st_save_bad", "Not saved"),
        "disconnect" => shared_say("gui.agent.st_disconnect_bad", "Not disconnected"),
        _ => shared_say("gui.agent.st_connect_bad", "Could not connect"),
    }
}

pub fn agent_why(kind: &str) -> String {
    shared_say(
        &format!("gui.agent.why_{kind}"),
        match kind {
            "sign_in" => "Needs sign-in",
            "setup" => "No provider yet",
            "api_key" => "API key rejected",
            "download" => "Download failed",
            "model" => "Model unavailable",
            "billing" => "Out of credit",
            "quota" => "Rate-limited",
            "network" => "Can't reach its provider",
            "silent" => "No reply in time",
            "upgrade" => "Version too old",
            "exited" => "Quit on start",
            "runtime" => "Node.js too old",
            "plan" => "Plan doesn't include it",
            "config" => "Config file broken",
            _ => "",
        },
    )
}

pub fn agent_bad_of(kind: &str, agent: &str) -> String {
    shared_say_fill(
        &format!("gui.agent.bad_{kind}"),
        &format!("{agent} failed"),
        &[("agent", agent)],
    )
}

pub fn agent_what_failed(row: &ExtAgentRow, failed: &AgentFailure) -> String {
    if let Some(remedy) = failed.remedy.as_ref()
        && let Some(kind) = remedy.known_kind()
    {
        return agent_bad_of(kind, &row.name);
    }
    let write = agent_refused_write(failed);
    let key = match write {
        "save" => "gui.agent.bad_save",
        "disconnect" => "gui.agent.bad_disconnect",
        _ => "gui.agent.bad_connect",
    };
    let fallback = match write {
        "save" => "Change not saved",
        "disconnect" => "{agent} disconnect failed",
        _ => "{agent} connection failed",
    };
    shared_say_fill(key, fallback, &[("agent", &row.name)])
}

pub fn agent_health(state: &State, row: &ExtAgentRow) -> AgentHealth {
    let shown = agent_shown(state, row);
    let testing = agent_testing(state, row);
    if shown == AgentShown::Pending || testing {
        return AgentHealth {
            tone: AgentTone::Busy,
            label: if testing {
                shared_say("gui.agent.testing_head", "Testing")
            } else {
                agent_pending_label(state, row)
            },
            from: None,
        };
    }
    if let Some(failed) = state.agent_failed.get(row.name.as_str()) {
        return AgentHealth {
            tone: AgentTone::Bad,
            label: agent_what_failed(row, failed),
            from: Some(AgentHealthFrom::Write),
        };
    }
    if row.last_test_ok == Some(false) && shown != AgentShown::Missing {
        return AgentHealth {
            tone: AgentTone::Bad,
            label: shared_say("gui.agent.hd_on_test_bad", "Connected \u{00b7} test failed"),
            from: Some(AgentHealthFrom::Test),
        };
    }
    if shown != AgentShown::On {
        return AgentHealth {
            tone: AgentTone::None,
            label: String::new(),
            from: None,
        };
    }
    if !row.builtin && row.probe_status == "attention" {
        return AgentHealth {
            tone: AgentTone::Warn,
            label: shared_say(
                "gui.agent.hd_on_attention",
                "Connected \u{00b7} needs a check",
            ),
            from: None,
        };
    }
    let label = if row.last_test_ok == Some(true) {
        shared_say("gui.agent.hd_on_tested", "Connected \u{00b7} test passed")
    } else {
        shared_say_fill(
            "gui.agent.hd_on_by",
            "Connected \u{00b7} {by}",
            &[("by", &agent_by(row))],
        )
    };
    AgentHealth {
        tone: AgentTone::Good,
        label,
        from: None,
    }
}

pub struct AgentVerdict {
    pub label: String,
    pub why: String,
    pub raw: String,
    pub remedy: Option<Remedy>,
    pub act: String,
    pub on_act: AgentVerdictAct,
    pub busy: bool,
    pub quiet: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum AgentVerdictAct {
    None,
    Retry,
    Retest,
}

pub fn agent_quiet(row: &ExtAgentRow, shown: AgentShown, health: &AgentHealth) -> AgentVerdict {
    let label = if health.tone == AgentTone::Warn {
        health.label.clone()
    } else if shown == AgentShown::On {
        if row.last_test_ok == Some(true) {
            let ago = agent_test_age(row.last_test_at_ms, crate::clock::now_ms());
            let passed = shared_say("gui.agent.hd_on_tested", "Connected \u{00b7} test passed");
            if ago.is_empty() {
                passed
            } else {
                format!("{passed} \u{b7} {ago}")
            }
        } else {
            shared_say("gui.agent.g_on", "Connected")
        }
    } else if shown == AgentShown::Missing {
        shared_say("gui.agent.g_missing", "Not installed")
    } else {
        shared_say("gui.agent.g_avail", "Available")
    };
    AgentVerdict {
        label,
        why: String::new(),
        raw: String::new(),
        remedy: None,
        act: String::new(),
        on_act: AgentVerdictAct::None,
        busy: false,
        quiet: true,
    }
}

pub fn agent_quiet_of(state: &State, row: &ExtAgentRow) -> AgentVerdict {
    let shown = agent_shown(state, row);
    let health = agent_health(state, row);
    agent_quiet(row, shown, &health)
}

pub fn agent_busy_verdict(label: String) -> AgentVerdict {
    AgentVerdict {
        label,
        why: String::new(),
        raw: String::new(),
        remedy: None,
        act: String::new(),
        on_act: AgentVerdictAct::None,
        busy: true,
        quiet: false,
    }
}

pub fn agent_verdict(
    state: &State,
    row: &ExtAgentRow,
    shown: AgentShown,
    opens: bool,
) -> Option<AgentVerdict> {
    if matches!(shown, AgentShown::Pending | AgentShown::Missing) {
        return None;
    }
    if let Some(failed) = state.agent_failed.get(row.name.as_str()) {
        let remedy = failed.remedy.clone();
        let why = match &remedy {
            Some(remedy) => remedy.known_kind().map(agent_why).unwrap_or_default(),
            None => shared_say(
                if opens {
                    "gui.agent.why_open"
                } else {
                    "gui.agent.why_hover"
                },
                if opens { "See why" } else { "Hover to see why" },
            ),
        };
        return Some(AgentVerdict {
            label: agent_refused_label(failed),
            why,
            raw: failed.detail.clone(),
            remedy,
            act: shared_say("gui.retry", "Retry"),
            on_act: AgentVerdictAct::Retry,
            busy: false,
            quiet: false,
        });
    }
    if agent_stage(row) == "unauthorized" {
        return None;
    }
    if agent_testing(state, row) {
        return Some(agent_busy_verdict(shared_say(
            "gui.agent.testing",
            "Testing",
        )));
    }
    if row.last_test_ok == Some(false) {
        let why = match row
            .last_test_remedy
            .as_ref()
            .and_then(|remedy| remedy.known_kind())
        {
            Some(kind) => agent_why(kind),
            None => agent_test_age(row.last_test_at_ms, crate::clock::now_ms()),
        };
        return Some(AgentVerdict {
            label: shared_say("gui.agent.st_test_bad", "Test failed"),
            why,
            raw: row.last_test_detail.clone().unwrap_or_default(),
            remedy: row.last_test_remedy.clone(),
            act: shared_say("gui.agent.test_again_short", "Retest"),
            on_act: AgentVerdictAct::Retest,
            busy: false,
            quiet: false,
        });
    }
    None
}

/// The line under a card's name: the catalogue's sentence, or the probe's
/// verdict when it has one, else how Raven reaches the agent.
pub fn agent_one_line(row: &ExtAgentRow) -> String {
    let short = agent_short(row);
    let stale = if agent_stage(row) == "stale" {
        shared_say("gui.agent.tag_stale", "Moved")
    } else {
        String::new()
    };
    let base = if !short.is_empty() {
        short
    } else if matches!(row.probe_status.as_str(), "attention" | "missing")
        && !row.probe_detail.is_empty()
    {
        row.probe_detail.clone()
    } else {
        agent_kind_label(&row.kind)
    };
    if stale.is_empty() {
        base
    } else {
        format!("{base} \u{b7} {stale}")
    }
}

/// The rows of one section, Raven's own first and the server's order
/// otherwise.
pub fn agent_section_rows(rows: &[ExtAgentRow], section: &str) -> Vec<ExtAgentRow> {
    let mut out: Vec<ExtAgentRow> = rows
        .iter()
        .filter(|row| agent_section(row) == section)
        .cloned()
        .collect();
    out.sort_by_key(|row| !agent_is_own(row));
    out
}

/// The cards one tab draws: All concatenates the three sections, each folded
/// on its own.
pub fn agent_tab_entries(rows: &[ExtAgentRow], tab: AgentFilter) -> Vec<AgentGridEntry> {
    let section = |name: &str| agent_grid_entries(&agent_section_rows(rows, name));
    match tab {
        AgentFilter::All => {
            let mut entries = section("on");
            entries.extend(section("avail"));
            entries.extend(section("missing"));
            entries
        }
        AgentFilter::On => section("on"),
        AgentFilter::Avail => section("avail"),
        AgentFilter::Missing => section("missing"),
    }
}

/// The reason a prompt hands to Raven: the classified title when there is
/// one, else the first line of the server's sentence.
pub fn agent_ask_reason(title: &str, raw: &str, classified: bool) -> String {
    let said = raw
        .lines()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .unwrap_or("");
    if classified || said.is_empty() {
        title.to_owned()
    } else if said.chars().count() > 160 {
        let cut: String = said.chars().take(157).collect();
        format!("{cut}...")
    } else {
        said.to_owned()
    }
}

/// A prompt that hands a failed agent to Raven, in the reader's language.
pub fn agent_ask_prompt(key: &str, name: &str, reason: &str) -> String {
    let fallback = match key {
        "gui.agent.ask_connect" => {
            "Connect the agent {name} for me. The last try failed: {reason}. Fix what you can yourself, and tell me only when something needs me."
        }
        "gui.agent.ask_test" => {
            "The agent {name} failed its last test: {reason}. Look into it and fix what you can yourself; tell me only when something needs me."
        }
        "gui.agent.ask_check" => {
            "The agent {name} is connected, but its check found a problem: {reason}. Look into it and fix what you can yourself; tell me only when something needs me."
        }
        _ => {
            "A change to the agent {name} did not go through: {reason}. Look into it and fix what you can yourself; tell me only when something needs me."
        }
    };
    shared_say_fill(key, fallback, &[("name", name), ("reason", reason)])
}

#[cfg(test)]
mod tests {
    use super::super::agent_sheet_tests::agent_row_for;
    use super::*;
    #[test]
    fn agent_effort_uses_the_current_menu_and_leaves_the_draft_and_chat_alone() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        let mut state = State::default();
        state.commands = Some(sender);
        state.effort = Some("low".into());
        let agent: ExtAgentRow = serde_json::from_value(json!({
            "name":"worker","kind":"acp","configured":true,"model_source":"agent",
            "effort":"medium","effort_choices":[{"value":"high"}]
        }))
        .unwrap();
        state.extagents_rows = Some(vec![agent]);
        state.open_agent("worker");
        state.agent_form.as_mut().unwrap().description = TextEdit::new("Draft");
        state.set_agent_effort("worker", Some("unknown".into()));
        state.set_agent_effort("worker", Some("high".into()));
        state.set_agent_effort("worker", None);
        assert!(
            matches!(actions.try_recv(), Ok(Action::SetAgentEffort {name,effort:Some(level)}) if name=="worker" && level=="high")
        );
        assert!(actions.try_recv().is_err());
        state.apply(
            Update::AgentSaved {
                name: "worker".into(),
                description: None,
                ok: true,
                detail: String::new(),
                remedy: None,
            },
            &mut Tx::default(),
        );
        let form = state.agent_form.as_ref().unwrap();
        assert_eq!(form.description.text, "Draft");
        assert!(form.saved_description.is_empty());
        assert_eq!(state.effort.as_deref(), Some("low"));
        state.set_agent_effort("worker", None);
        assert!(matches!(
            actions.try_recv(),
            Ok(Action::SetAgentEffort { effort: None, .. })
        ));
    }

    #[test]
    fn a_preset_holds_its_model_until_connect_and_discards_a_withdrawn_choice() {
        for withdrawn in [false, true] {
            let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
            let mut state = State::default();
            state.commands = Some(sender);
            state.extagents_rows = Some(vec![
                serde_json::from_value(json!({
                    "name":"new","kind":"acp","model_source":"agent",
                    "model_choices":[{"value":"v1"}],"effort_choices":[{"value":"high"}]
                }))
                .unwrap(),
            ]);
            state.open_agent("new");
            state.set_agent_model("new", Some("v1".into()));
            state.set_agent_effort("new", Some("high".into()));
            if withdrawn {
                state.extagents_rows.as_mut().unwrap()[0]
                    .model_choices
                    .clear();
            }
            state.connect_agent();
            assert!(
                matches!(actions.try_recv(), Ok(Action::ConnectAgent{model,..}) if model.as_deref() == (!withdrawn).then_some("v1"))
            );
            assert!(actions.try_recv().is_err());
        }
    }

    #[test]
    fn an_upgrade_asks_in_the_global_confirm_and_writes_the_recorded_entry() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        let mut state = State::default();
        state.commands = Some(sender);
        let mut row = agent_row_for("legacy");
        row.upgrade_to = Some("acp".into());
        assert_eq!(agent_stage(&row), "live");
        row.enabled = false;
        row.needs_auth = true;
        assert_eq!(agent_stage(&row), "unauthorized");
        row.needs_auth = false;
        assert_eq!(agent_stage(&row), "stale");
        state.extagents_rows = Some(vec![row.clone()]);
        state.open_agent("legacy");
        state.ask_agent_upgrade();
        let dialog = state.app_confirm.as_ref().expect("the migration question");
        assert_eq!(dialog.title, "Switch transport");
        assert!(dialog.body.contains("legacy"));
        assert!(dialog.body.contains("ACP"));
        assert!(matches!(
            &dialog.action,
            AppConfirmAction::MigrateAgent(upgrade) if upgrade.name == "legacy"
        ));
        assert!(actions.try_recv().is_err());
        state.answer_app_confirm(false);
        assert!(state.app_confirm.is_none());
        assert!(actions.try_recv().is_err());
        state.ask_agent_upgrade();
        state.answer_app_confirm(true);
        assert!(
            matches!(actions.try_recv(), Ok(Action::MigrateAgent(upgrade)) if upgrade.name == "legacy")
        );
    }
    #[test]
    fn only_a_lightweight_read_can_keep_health_from_the_same_agent() {
        let mut state = State::default();
        let ready = agent_row_for("worker");
        let mut unknown = ready.clone();
        unknown.probe_status = "unknown".into();
        unknown.group = "uninstalled".into();
        for (probed, changed, expected) in [
            (false, false, "ready"),
            (true, false, "unknown"),
            (false, true, "unknown"),
        ] {
            state.extagents_rows = Some(vec![ready.clone()]);
            let mut next = unknown.clone();
            if changed {
                next.kind = "acp".into();
            }
            state.apply(
                Update::ExtAgents {
                    rows: vec![next],
                    probed,
                },
                &mut Tx::default(),
            );
            assert_eq!(state.agent_row("worker").unwrap().probe_status, expected);
        }
    }

    fn family_row(
        name: &str,
        preset: &str,
        configured: bool,
        enabled: bool,
        probe: &str,
    ) -> ExtAgentRow {
        let mut row = agent_row_for(name);
        row.preset = Some(preset.into());
        row.kind = "acp".into();
        row.configured = configured;
        row.enabled = enabled;
        row.probe_status = probe.into();
        row.group = "presets".into();
        row
    }

    fn entry_names(entries: &[AgentGridEntry]) -> Vec<String> {
        let mut names = Vec::new();
        for entry in entries {
            match entry {
                AgentGridEntry::Row(row) => names.push(row.name.clone()),
                AgentGridEntry::Family { members, .. } => {
                    names.extend(members.iter().map(|member| member.name.clone()));
                }
            }
        }
        names.sort();
        names
    }

    #[test]
    fn a_preset_family_folds_unconfigured_members_once_and_keeps_connected_rows() {
        let claude = family_row("mirasim_claude", "mirasim_claude", true, true, "ready");
        let codex = family_row("mirasim_codex", "mirasim_codex", false, false, "ready");
        let kimi = family_row("mirasim_kimi", "mirasim_kimi", false, false, "ready");
        let other = agent_row_for("codex");
        let entries =
            agent_grid_entries(&[claude.clone(), codex.clone(), kimi.clone(), other.clone()]);
        assert_eq!(entries.len(), 3);
        match &entries[0] {
            AgentGridEntry::Row(row) => assert_eq!(row.name, "mirasim_claude"),
            _ => panic!("a connected member stays its own row"),
        }
        match &entries[1] {
            AgentGridEntry::Family {
                family,
                section,
                members,
            } => {
                assert_eq!(*family, "mirasim");
                assert_eq!(*section, "avail");
                assert_eq!(
                    members
                        .iter()
                        .map(|member| member.name.as_str())
                        .collect::<Vec<_>>(),
                    vec!["mirasim_codex", "mirasim_kimi"]
                );
            }
            _ => panic!("the unconfigured members fold into the family card"),
        }
        assert_eq!(
            entry_names(&entries),
            vec!["codex", "mirasim_claude", "mirasim_codex", "mirasim_kimi"]
        );
        let single = agent_grid_entries(&[claude, codex]);
        assert!(
            single
                .iter()
                .all(|entry| matches!(entry, AgentGridEntry::Row(_)))
        );
        assert_eq!(single.len(), 2);
    }

    #[test]
    fn a_family_split_across_sections_gets_one_card_per_section_with_every_member_once() {
        let claude = family_row("mirasim_claude", "mirasim_claude", true, true, "ready");
        let codex = family_row("mirasim_codex", "mirasim_codex", false, false, "ready");
        let kimi = family_row("mirasim_kimi", "mirasim_kimi", false, false, "ready");
        let grok = family_row("mirasim_grok", "mirasim_grok", false, false, "missing");
        let dsh = family_row("mirasim_dsh", "mirasim_dsh", false, false, "missing");
        let entries = agent_grid_entries(&[
            claude.clone(),
            codex.clone(),
            grok.clone(),
            kimi.clone(),
            dsh.clone(),
        ]);
        let families: Vec<(&str, usize)> = entries
            .iter()
            .filter_map(|entry| match entry {
                AgentGridEntry::Family {
                    section, members, ..
                } => Some((*section, members.len())),
                _ => None,
            })
            .collect();
        assert_eq!(families, vec![("avail", 2), ("missing", 2)]);
        assert_eq!(
            entry_names(&entries),
            vec![
                "mirasim_claude",
                "mirasim_codex",
                "mirasim_dsh",
                "mirasim_grok",
                "mirasim_kimi"
            ]
        );
    }

    #[test]
    fn family_members_and_counts_follow_the_visible_cards() {
        let mut state = State::default();
        let claude = family_row("mirasim_claude", "mirasim_claude", true, true, "ready");
        let codex = family_row("mirasim_codex", "mirasim_codex", false, false, "ready");
        let kimi = family_row("mirasim_kimi", "mirasim_kimi", false, false, "ready");
        state.extagents_rows = Some(vec![claude.clone(), codex.clone(), kimi.clone()]);
        assert_eq!(state.agent_filter_counts(), (2, 1, 1, 0));
        assert_eq!(
            state
                .agent_family_members("mirasim")
                .iter()
                .map(|row| row.name.as_str())
                .collect::<Vec<_>>(),
            vec!["mirasim_codex", "mirasim_kimi"]
        );
        state.open_agent_family("mirasim");
        assert_eq!(state.agent_family_selected.as_deref(), Some("mirasim"));
        assert!(state.agent_selected.is_none());
        let mut connected = codex;
        connected.configured = true;
        connected.enabled = true;
        state.apply(
            Update::ExtAgents {
                rows: vec![claude, connected, kimi],
                probed: true,
            },
            &mut Tx::default(),
        );
        assert!(state.agent_family_selected.is_none());
        assert!(!state.agent_family_folded("mirasim"));
        let entries = state.agent_entries();
        assert_eq!(entries.len(), 3);
        assert!(
            entries
                .iter()
                .all(|entry| matches!(entry, AgentGridEntry::Row(_)))
        );
        assert_eq!(state.agent_filter_counts(), (3, 2, 1, 0));
    }

    #[test]
    fn a_family_member_connects_from_the_picker_and_a_refused_one_does_not() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        let mut state = State::default();
        state.commands = Some(sender);
        let mut row = family_row("mirasim_codex", "mirasim_codex", false, false, "ready");
        row.description = "Codex via Mira.".into();
        let mut refused = family_row("mirasim_kimi", "mirasim_kimi", false, false, "ready");
        refused.needs_auth = true;
        state.extagents_rows = Some(vec![row, refused]);
        state.open_agent_family("mirasim");
        state.connect_agent_member("mirasim_kimi");
        assert!(actions.try_recv().is_err());
        state.connect_agent_member("mirasim_codex");
        match actions.try_recv() {
            Ok(Action::ConnectAgent {
                name,
                preset,
                model,
                description,
                api_key,
                machine,
                remote_cwd,
            }) => {
                assert_eq!(name, "mirasim_codex");
                assert_eq!(preset, "mirasim_codex");
                assert!(model.is_none());
                assert_eq!(description, "");
                assert!(api_key.is_empty());
                assert!(machine.is_empty());
                assert!(remote_cwd.is_empty());
            }
            _ => panic!("expected a ConnectAgent action"),
        }
        assert_eq!(state.agent_busy.as_deref(), Some("mirasim_codex"));
    }

    #[test]
    fn a_test_time_reads_in_the_largest_unit_that_is_not_zero() {
        crate::i18n::set_language("en");
        let now = 10_000_000_000u64;
        assert_eq!(agent_test_age(None, now), "");
        assert_eq!(agent_test_age(Some(0), now), "");
        assert_eq!(agent_test_age(Some(now - 30_000), now), "just now");
        assert_eq!(agent_test_age(Some(now - 5 * 60_000), now), "5m ago");
        assert_eq!(agent_test_age(Some(now - 2 * 3_600_000), now), "2h ago");
        assert_eq!(agent_test_age(Some(now - 3 * 86_400_000), now), "3d ago");
        assert_eq!(
            agent_last_test_title(true, Some(now - 5 * 60_000), now),
            "Last test passed 5m ago"
        );
        assert_eq!(
            agent_last_test_title(false, Some(now - 2 * 3_600_000), now),
            "Last test failed 2h ago"
        );
        assert_eq!(agent_last_test_title(false, None, now), "Last test failed");
    }

    #[test]
    fn a_remedy_kind_names_its_fix_and_prints_only_a_usable_command() {
        crate::i18n::set_language("en");
        let runtime = Remedy {
            kind: "runtime".into(),
            command: "nvm install 22".into(),
            then: String::new(),
            needs: "22".into(),
            found: "18.20.8".into(),
        };
        assert_eq!(runtime.known_kind(), Some("runtime"));
        assert_eq!(remedy_command("runtime", &runtime), "nvm install 22");
        assert_eq!(remedy_why("runtime"), "Node.js too old");
        let lead = remedy_lead("runtime", &runtime, "Codex", "Test again");
        assert!(lead.contains("Node.js 22"));
        assert!(lead.contains("18.20.8"));
        assert!(lead.contains("Test again"));
        let bare = Remedy {
            found: String::new(),
            ..runtime.clone()
        };
        assert_eq!(bare.known_kind(), Some("exited"));
        let unknown = Remedy {
            kind: "reboot".into(),
            ..Remedy::default()
        };
        assert_eq!(unknown.known_kind(), None);
        let key = Remedy {
            kind: "api_key".into(),
            command: "should-not-print".into(),
            ..Remedy::default()
        };
        assert_eq!(remedy_command("api_key", &key), "");
        assert_eq!(
            remedy_lead("api_key", &key, "GPT", "Connect"),
            "Enter a valid key, then press Connect."
        );
        let setup = Remedy {
            kind: "setup".into(),
            command: "hermes model".into(),
            then: String::new(),
            ..Remedy::default()
        };
        assert_eq!(
            remedy_lead("setup", &setup, "Hermes", "Connect"),
            "Run the command below to choose a provider, then press Connect."
        );
        let then = Remedy {
            then: "/auth".into(),
            ..setup
        };
        assert_eq!(
            remedy_lead("setup", &then, "Hermes", "Connect"),
            "Set up a provider and key in the two steps below, then press Connect."
        );
    }

    #[test]
    fn a_failed_test_names_the_press_the_row_can_make() {
        let mut on = agent_row_for("codex");
        on.last_test_ok = Some(false);
        assert_eq!(agent_test_press_label(&on), "Test again");
        let mut unauthorized = agent_row_for("claude");
        unauthorized.configured = false;
        unauthorized.enabled = false;
        unauthorized.kind = "acp".into();
        unauthorized.needs_auth = true;
        unauthorized.last_test_ok = Some(false);
        assert_eq!(agent_test_press_label(&unauthorized), "Test");
        let mut add = agent_row_for("qwen");
        add.configured = false;
        add.enabled = false;
        add.last_test_ok = Some(false);
        assert_eq!(agent_test_press_label(&add), "Connect");
        let mut missing = agent_row_for("grok");
        missing.configured = false;
        missing.enabled = false;
        missing.probe_status = "missing".into();
        assert_eq!(agent_test_press_label(&missing), "");
        let mut builtin = agent_row_for("raven");
        builtin.builtin = true;
        assert_eq!(agent_test_press_label(&builtin), "");
    }

    #[test]
    fn a_remembered_test_carries_its_time_and_remedy_from_the_wire() {
        let row: ExtAgentRow = serde_json::from_value(json!({
            "name": "hermes",
            "preset": "hermes",
            "kind": "cli",
            "last_test_ok": false,
            "last_test_at_ms": 1767000000123u64,
            "last_test_remedy": {"kind": "setup", "command": "hermes model"}
        }))
        .unwrap();
        assert_eq!(row.last_test_at_ms, Some(1767000000123));
        let remedy = row.last_test_remedy.unwrap();
        assert_eq!(remedy.known_kind(), Some("setup"));
        assert_eq!(remedy.command, "hermes model");
        let missing: ExtAgentRow = serde_json::from_value(json!({"name": "codex"})).unwrap();
        assert!(missing.last_test_at_ms.is_none());
        assert!(missing.last_test_remedy.is_none());
    }
    #[test]
    fn the_catalogue_follows_presets_names_and_dynamic_mira_ids() {
        crate::i18n::set_language("en");
        let row = |name: &str, preset: Option<&str>| ExtAgentRow {
            probe_missing: None,
            routes: Vec::new(),
            name: name.into(),
            preset: preset.map(str::to_owned),
            kind: "acp".into(),
            description: String::new(),
            enabled: false,
            configured: false,
            builtin: false,
            vendored: false,
            own: false,
            machine: None,
            probe_status: "ready".into(),
            probe_detail: String::new(),
            group: String::new(),
            has_api_key: false,
            stateful: false,
            test_running: false,
            building: false,
            installation: None,
            model: None,
            model_choices: Vec::new(),
            effort_choices: Vec::new(),
            effort: None,
            needs_auth: false,
            last_test_ok: None,
            last_test_detail: None,
            last_test_at_ms: None,
            last_test_remedy: None,
            upgrade_to: None,
            model_source: String::new(),
        };
        let codex = row("codex", Some("codex"));
        assert_eq!(agent_short(&codex), "OpenAI's coding agent");
        assert_eq!(agent_by(&codex), "OpenAI");
        let install = agent_install_of(&codex);
        assert_eq!(install.cmd, Some("npm install -g @openai/codex"));
        assert_eq!(install.site, Some("openai.com/codex"));
        // A Mira agent the static table has never heard of still wears the
        // Mira sentence and site, and its mark falls back to Mira's own.
        let dynamic = row("work-Mira", Some("mirasim_new_agent"));
        assert_eq!(agent_short(&dynamic), "A coding agent run through Mira");
        assert_eq!(agent_by(&dynamic), "");
        assert_eq!(agent_install_of(&dynamic).site, Some("mira.pro/download"));
        assert_eq!(
            crate::brand::mark_file(dynamic.preset.as_deref(), false, Some(&dynamic.name)),
            Some("mirasim")
        );
        assert_eq!(agent_family_of(&dynamic), Some("mirasim"));
        // A missing npx is Node.js rather than the agent's own installer.
        let mut npx = row("codex", Some("codex"));
        npx.probe_missing = Some("npx".into());
        let source = agent_install_of(&npx);
        assert!(source.node);
        assert_eq!(source.cmd, None);
        assert_eq!(source.site, Some("nodejs.org"));
        let own = row("Raven-Code", None);
        assert!(
            agent_is_own(&own),
            "a catalogue own name is own on an older server"
        );
        let custom = row("My Agent", None);
        assert!(!agent_is_own(&custom));
        let mut own = own;
        own.vendored = true;
        assert!(agent_is_own(&own));
        assert_eq!(agent_short(&own), "Writes code, runs it, fixes bugs");
        let builtin = row("Raven", None);
        let mut builtin = builtin;
        builtin.builtin = true;
        assert_eq!(agent_by(&builtin), "Built into Raven");
    }

    #[test]
    fn the_health_verdict_reads_writes_tests_and_probes_in_order() {
        crate::i18n::set_language("en");
        let mut state = State::default();
        let mut row = agent_row_for("codex");
        row.kind = "cli".into();
        row.enabled = true;
        row.configured = true;
        row.last_test_ok = Some(false);
        row.last_test_at_ms = Some(crate::clock::now_ms().saturating_sub(2 * 3_600_000));
        row.last_test_remedy = Some(Remedy {
            kind: "model".into(),
            command: "codex".into(),
            then: "/auth".into(),
            ..Remedy::default()
        });
        state.extagents_rows = Some(vec![row.clone()]);
        let health = agent_health(&state, &row);
        assert_eq!(health.tone, AgentTone::Bad);
        assert_eq!(health.label, "Connected \u{00b7} test failed");
        let verdict =
            agent_verdict(&state, &row, AgentShown::On, true).expect("a failed test verdict");
        assert_eq!(verdict.label, "Test failed");
        assert_eq!(verdict.why, "Model unavailable");
        assert_eq!(verdict.act, "Retest");
        assert!(matches!(verdict.on_act, AgentVerdictAct::Retest));
        state.agent_failed.insert(
            "codex".into(),
            AgentFailure {
                kind: AgentFailureKind::Save,
                detail: "the key was rejected.".into(),
                remedy: None,
            },
        );
        let health = agent_health(&state, &row);
        assert_eq!(health.tone, AgentTone::Bad);
        assert_eq!(health.label, "Change not saved");
        let verdict =
            agent_verdict(&state, &row, AgentShown::Failed, true).expect("a write refusal");
        assert_eq!(verdict.act, "Retry");
        let reason = agent_ask_reason(&verdict.label, &verdict.raw, false);
        assert_eq!(reason, "the key was rejected.");
        state.agent_failed.clear();
        row.last_test_ok = Some(true);
        row.probe_status = "attention".into();
        let health = agent_health(&state, &row);
        assert_eq!(health.tone, AgentTone::Warn);
        assert_eq!(health.label, "Connected \u{00b7} needs a check");
        row.probe_status = "ready".into();
        let health = agent_health(&state, &row);
        assert_eq!(health.tone, AgentTone::Good);
        assert_eq!(health.label, "Connected \u{00b7} test passed");
        row.last_test_ok = None;
        let health = agent_health(&state, &row);
        assert_eq!(health.tone, AgentTone::Good);
        assert_eq!(health.label, "Connected \u{00b7} OpenAI");
    }

    #[test]
    fn an_installation_view_tracks_busy_failed_and_installed() {
        crate::i18n::set_language("en");
        let mut state = State::default();
        let mut row = agent_row_for("codex");
        row.kind = "cli".into();
        row.configured = false;
        row.enabled = false;
        row.probe_status = "missing".into();
        row.installation = Some(crate::protocol::AgentInstallation {
            availability: "auto".into(),
            reason: String::new(),
            method: Some("npx".into()),
            prepared: None,
            candidate_version: None,
            operation: None,
        });
        let view = agent_installation_view(&state, &row).expect("local install");
        assert!(view.action);
        assert_eq!(view.label, "");
        assert!(!view.failed);
        row.installation.as_mut().unwrap().operation =
            Some(crate::protocol::AgentInstallOperation {
                state: "queued".into(),
                phase: String::new(),
                detail: String::new(),
                error_code: None,
                retryable: false,
                ..Default::default()
            });
        let view = agent_installation_view(&state, &row).expect("local install");
        assert!(view.busy);
        assert_eq!(view.label, "Queued");
        row.installation.as_mut().unwrap().operation =
            Some(crate::protocol::AgentInstallOperation {
                state: "failed".into(),
                phase: String::new(),
                detail: "npm refused".into(),
                error_code: Some("npm_upgrade_required".into()),
                retryable: false,
                ..Default::default()
            });
        let view = agent_installation_view(&state, &row).expect("local install");
        assert!(view.failed);
        assert_eq!(view.label, "failed");
        assert_eq!(view.detail, "Upgrade npm to 11.16.0 or later, then retry.");
        state
            .agent_install_errors
            .insert("codex".into(), "network down".into());
        let view = agent_installation_view(&state, &row).expect("local install");
        assert_eq!(view.raw, "network down");
        // A Claude Code preset on this computer stays installable; one that
        // came back from the server without the installer is not.
        let mut no_installer = row.clone();
        no_installer.installation = None;
        assert!(agent_installation_view(&state, &no_installer).is_none());
    }

    #[test]
    fn the_agent_tabs_count_cards_and_keep_a_connected_member_visible_once() {
        let claude = family_row("mirasim_claude", "mirasim_claude", true, true, "ready");
        let mut codex = family_row("mirasim_codex", "mirasim_codex", false, false, "ready");
        codex.description = "Codex via Mira.".into();
        let kimi = family_row("mirasim_kimi", "mirasim_kimi", false, false, "ready");
        let grok = family_row("mirasim_grok", "mirasim_grok", false, false, "missing");
        let dsh = family_row("mirasim_dsh", "mirasim_dsh", false, false, "missing");
        let rows = vec![claude, codex, kimi, grok, dsh];
        let all = agent_tab_entries(&rows, AgentFilter::All);
        assert_eq!(all.len(), 3, "one connected row, two split family cards");
        let family_sections: Vec<&str> = all
            .iter()
            .filter_map(|entry| match entry {
                AgentGridEntry::Family { section, .. } => Some(*section),
                _ => None,
            })
            .collect();
        assert_eq!(family_sections, vec!["avail", "missing"]);
        let connected: Vec<&str> = all
            .iter()
            .filter_map(|entry| match entry {
                AgentGridEntry::Row(row) => Some(row.name.as_str()),
                _ => None,
            })
            .collect();
        assert_eq!(connected, vec!["mirasim_claude"]);
        let avail = agent_tab_entries(&rows, AgentFilter::Avail);
        assert_eq!(avail.len(), 1);
        match &avail[0] {
            AgentGridEntry::Family { members, .. } => {
                assert_eq!(
                    members
                        .iter()
                        .map(|row| row.name.as_str())
                        .collect::<Vec<_>>(),
                    vec!["mirasim_codex", "mirasim_kimi"]
                );
            }
            _ => panic!("the available tab folds the unconfigured members"),
        }
        let missing = agent_tab_entries(&rows, AgentFilter::Missing);
        assert_eq!(missing.len(), 1);
        match &missing[0] {
            AgentGridEntry::Family {
                section, members, ..
            } => {
                assert_eq!(*section, "missing");
                assert_eq!(
                    members
                        .iter()
                        .map(|row| row.name.as_str())
                        .collect::<Vec<_>>(),
                    vec!["mirasim_grok", "mirasim_dsh"]
                );
            }
            _ => panic!("the missing tab folds its own unconfigured members"),
        }
    }

    #[test]
    fn the_effort_rungs_fall_back_to_a_list_when_the_ladder_does_not_fit() {
        crate::i18n::set_language("en");
        let mut row = agent_row_for("mira_agent");
        row.kind = "acp".into();
        row.effort_choices = vec![
            ModelChoice {
                value: "low".into(),
                name: "Low".into(),
                group: String::new(),
            },
            ModelChoice {
                value: "high".into(),
                name: "High".into(),
                group: String::new(),
            },
        ];
        let rungs = agent_effort_rungs(&row).expect("two rungs fit");
        assert_eq!(
            rungs,
            vec![
                (String::new(), "Default".to_owned()),
                ("low".into(), "Low".into()),
                ("high".into(), "High".into())
            ]
        );
        row.effort = Some("max".into());
        assert!(agent_effort_rungs(&row).is_none());
        row.effort = None;
        row.effort_choices = (0..5)
            .map(|index| ModelChoice {
                value: format!("r{index}"),
                name: format!("R{index}"),
                group: String::new(),
            })
            .collect();
        assert!(agent_effort_rungs(&row).is_none());
    }
    #[test]
    fn the_bare_remedy_leads_match_the_shared_copy() {
        let setup = Remedy {
            kind: "setup".into(),
            ..Remedy::default()
        };
        assert_eq!(
            remedy_lead("setup", &setup, "Hermes", "Connect"),
            "Sign in to Hermes first, then press Connect."
        );
        let plan = Remedy {
            kind: "plan".into(),
            command: "https://example.test/plans".into(),
            ..Remedy::default()
        };
        assert_eq!(
            remedy_lead("plan", &plan, "Codex", "Retry"),
            "Get a plan that includes it, then press Retry."
        );
        let bare_plan = Remedy {
            command: String::new(),
            ..plan.clone()
        };
        assert_eq!(
            remedy_lead("plan", &bare_plan, "Codex", "Retry"),
            "Get a plan that includes it, then press Retry."
        );
    }

    #[test]
    fn a_row_without_a_sheet_says_its_verdict_and_the_command_to_run() {
        let mut row = agent_row_for("codex");
        row.enabled = true;
        let mut state = State::default();
        state.extagents_rows = Some(vec![row.clone()]);
        state.agent_failed.insert(
            "codex".into(),
            AgentFailure {
                kind: AgentFailureKind::Connect,
                detail: "no route".into(),
                remedy: Some(Remedy {
                    kind: "network".into(),
                    command: "curl https://example.test".into(),
                    ..Remedy::default()
                }),
            },
        );
        let (label_text, said) = agent_row_say(&state, &row).expect("the failure is said");
        assert_eq!(label_text, "Could not connect");
        assert_eq!(
            said,
            "Can't reach its provider; run curl https://example.test in a terminal to see why, then press Retry"
        );
        let mut download = row.clone();
        download.last_test_ok = Some(false);
        download.last_test_remedy = Some(Remedy {
            kind: "download".into(),
            ..Remedy::default()
        });
        state.agent_failed.clear();
        let (label_text, said) = agent_row_say(&state, &download).expect("the fail is said");
        assert_eq!(label_text, "Test failed");
        assert_eq!(
            said,
            "Download failed; check the network, the npm registry or the proxy, then press Retest"
        );
    }

    #[test]
    fn cancelling_an_upgrade_clears_the_question() {
        let mut state = State::default();
        let mut row = agent_row_for("legacy");
        row.upgrade_to = Some("acp".into());
        row.enabled = false;
        state.extagents_rows = Some(vec![row.clone()]);
        state.open_agent("legacy");
        state.ask_agent_upgrade();
        assert!(state.app_confirm.is_some());
        state.answer_app_confirm(false);
        assert!(state.app_confirm.is_none());
    }
}
