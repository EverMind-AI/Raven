//! Model and effort selection and confirmed transport upgrades in Agent Hub.

use super::*;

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
}
