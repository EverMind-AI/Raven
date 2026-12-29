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
pub fn remedy_lead(kind: &str, remedy: &Remedy, agent: &str, button: &'static str) -> String {
    let button = crate::i18n::tr(button);
    let command = !remedy_command(kind, remedy).is_empty();
    let then = command && !remedy.then.is_empty();
    let template = match kind {
        "sign_in" if command => "Run the command below to sign in, then press {button}.",
        "sign_in" => "Sign in to {agent} first, then press {button}.",
        "setup" if command && then => {
            "Set up a provider and key in the two steps below, then press {button}."
        }
        "setup" if command => "Run the command below to choose a provider, then press {button}.",
        "setup" => "Set up a model provider and key, then press {button}.",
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
        "plan" if command => "Open the link below to upgrade your plan, then press {button}.",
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
        members.sort_by(|a, b| a.group.cmp(&b.group).then(a.name.cmp(&b.name)));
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
        self.agent_upgrade_ask = None;
        self.agent_remove_ask = None;
        self.agent_model_open = false;
        self.agent_form = None;
        self.agent_selected = None;
        self.agent_family_selected = Some(family.to_owned());
    }

    /// Connect one unconfigured preset straight from the family picker.
    pub fn connect_agent_member(&mut self, name: &str) {
        if self.agent_busy.is_some() {
            return;
        }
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
        let Some(preset) = row.preset.clone() else {
            return;
        };
        self.agent_busy = Some(name.to_owned());
        self.agent_busy_note = Some("Connecting.".into());
        self.agent_failed.remove(name);
        if !self.dispatch(Action::ConnectAgent {
            name: name.to_owned(),
            preset,
            model: None,
            description: row.description.clone(),
            api_key: String::new(),
            machine: String::new(),
            remote_cwd: String::new(),
        }) {
            self.agent_busy = None;
            self.agent_busy_note = None;
        }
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

    fn write_agent(&mut self, name: &str, action: Action, note: &str) {
        if self.agent_busy.is_none() && self.dispatch(action) {
            self.agent_busy = Some(name.into());
            self.agent_busy_note = Some(note.into());
            self.agent_failed.remove(name);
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
            if agent_stage(row) == "add" {
                if let Some(form) = &mut self.agent_form
                    && form.name == name
                {
                    form.model = model;
                }
                return;
            }
        }
        self.write_agent(
            name,
            Action::SetAgentModel {
                name: name.into(),
                model,
                provider,
            },
            "Saving.",
        );
    }

    pub fn set_agent_effort(&mut self, name: &str, effort: Option<String>) {
        let Some(row) = self.agent_row(name) else {
            return;
        };
        if row.kind != "acp"
            || (!row.configured && !row.vendored && !row.builtin)
            || matches!(agent_stage(row), "stale" | "unauthorized")
            || self.agent_menu_pending.contains(name)
            || row.effort == effort
            || effort.as_ref().is_some_and(|value| {
                value.is_empty() || !row.effort_choices.iter().any(|c| c.value == *value)
            })
        {
            return;
        }
        self.write_agent(
            name,
            Action::SetAgentEffort {
                name: name.into(),
                effort,
            },
            "Saving.",
        );
    }

    pub fn ask_agent_upgrade(&mut self) {
        self.agent_remove_ask = None;
        self.agent_upgrade_ask = self
            .agent_selected
            .as_deref()
            .and_then(|name| self.agent_row(name))
            .and_then(AgentUpgrade::from_row);
    }

    pub fn confirm_agent_upgrade(&mut self) {
        let Some(upgrade) = self.agent_upgrade_ask.take() else {
            return;
        };
        let name = upgrade.name.clone();
        if self.agent_selected.as_ref() == Some(&name)
            && self
                .agent_row(&name)
                .and_then(AgentUpgrade::from_row)
                .as_ref()
                == Some(&upgrade)
        {
            self.write_agent(
                &name,
                Action::MigrateAgent(upgrade),
                "Upgrading connection...",
            );
        }
    }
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
    fn an_upgrade_requires_confirmation_of_the_same_disabled_entry() {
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
        state.toggle_agent("legacy", true);
        state.ask_agent_upgrade();
        row.description = "Changed elsewhere".into();
        state.apply(
            Update::ExtAgents {
                rows: vec![row],
                probed: true,
            },
            &mut Tx::default(),
        );
        state.confirm_agent_upgrade();
        assert!(actions.try_recv().is_err());
        state.ask_agent_upgrade();
        state.confirm_agent_upgrade();
        assert!(
            matches!(actions.try_recv(), Ok(Action::MigrateAgent(upgrade)) if upgrade.description=="Changed elsewhere")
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
                assert_eq!(description, "Codex via Mira.");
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
}
