//! First-run wizard navigation and the optional agent import.

use super::*;

impl State {
    pub fn check_setup(&mut self) {
        if self.onboard_checked {
            return;
        }
        self.onboard_checked = true;
        self.dispatch(Action::CheckSetup);
    }

    pub fn open_onboard(&mut self) {
        self.onboard_open = true;
        self.onboard_skipped = [false; 4];
        self.onboard_sync_pick.clear();
        self.onboard_restart = false;
        self.onboard_vendor_menu = None;
        self.onboard_lang_open = false;
        self.role_picker = None;
        self.provider = None;
        self.provider_key = TextEdit::new("");
        self.provider_base = TextEdit::new("");
        self.provider_status = None;
        self.onboard_busy = false;
        self.onboard_step = 0;
        self.onboard_status = None;
        self.settings_open = false;
        self.skills_open = false;
        self.workspace_open = false;
        self.tasks_open = false;
        self.dag_open = false;
        self.memory_open = false;
        self.knowledge_open = false;
        self.subagents_open = false;
        self.extagents_open = false;
        self.trajectory_open = false;
        self.browser_open = false;
        self.desk_open = false;
        self.desk_palette_open = false;
        self.reload_roles();
        if self.onboard_full {
            self.extagents_busy = self.dispatch(Action::LoadExtAgents);
            self.dispatch(Action::ScanOnboard { advance: false });
        }
    }

    pub(super) fn complete_onboard(&mut self) {
        self.onboard_checked = true;
        self.close_onboard();
        self.dispatch(Action::LoadImportStatus);
    }

    pub fn close_onboard(&mut self) {
        self.onboard_open = false;
        self.onboard_busy = false;
        self.onboard_status = None;
        self.onboard_lang_open = false;
        self.onboard_vendor_menu = None;
        self.onboard_search_key = TextEdit::new("");
        self.onboard_fetch_key = TextEdit::new("");
        self.role_picker = None;
    }

    pub fn toggle_onboard_lang(&mut self) {
        self.onboard_lang_open = !self.onboard_lang_open;
        self.onboard_vendor_menu = None;
    }

    // React keeps the connector and sync bodies available but hides them on first run.
    pub fn onboard_steps(&self) -> u8 {
        if self.onboard_full { 4 } else { 2 }
    }

    pub(super) fn onboard_add_provider(&mut self, role: &str) {
        let mut off = self
            .models
            .iter()
            .flat_map(|o| o.providers.iter())
            .filter(|p| !p.authenticated);
        let fit = off.clone().find(|p| {
            if role_media_kind(role).is_some() {
                return p.slug == "openrouter";
            }
            role_everos_section(role).is_some_and(|section| {
                self.everos_roles
                    .as_ref()
                    .and_then(|roles| roles.supports.get(&p.slug))
                    .is_some_and(|supported| supported.iter().any(|entry| entry == section))
            })
        });
        if let Some(provider) = fit.or_else(|| off.next()) {
            let slug = provider.slug.clone();
            self.onboard_step = 0;
            self.role_picker = None;
            self.onboard_status = None;
            self.select_provider(&slug);
        }
    }

    pub fn onboard_connect(&mut self, slug: &str) {
        let Some(p) = self
            .models
            .as_ref()
            .and_then(|options| options.providers.iter().find(|p| p.slug == slug))
        else {
            return;
        };
        if p.accepts_api_key && p.auth_type != "local" && self.provider_key.text.trim().is_empty() {
            self.onboard_status = crate::i18n::shared("gui.settings.providers.key_first");
            return;
        }
        if p.needs_api_base && self.provider_base.text.trim().is_empty() {
            self.onboard_status = crate::i18n::shared("gui.settings.providers.base_first");
            return;
        }
        self.onboard_status = None;
        self.provider = Some(slug.to_owned());
        self.save_key();
    }

    pub fn onboard_model_done(&self) -> bool {
        self.models.as_ref().is_some_and(|options| {
            !options.model.is_empty()
                && options
                    .providers
                    .iter()
                    .any(|provider| provider.authenticated)
        })
    }

    pub fn onboard_agents(&self) -> impl Iterator<Item = &ExtAgentRow> {
        self.extagents_rows.iter().flatten().filter(|agent| {
            !agent.builtin
                && !agent.building
                && agent.kind != "openai"
                && agent_section(agent) != "missing"
        })
    }

    pub fn onboard_sources(
        &self,
    ) -> impl Iterator<Item = (&ExtAgentRow, Option<&crate::protocol::ImportPlatform>)> {
        self.onboard_agents()
            .filter(|a| !a.own && !a.vendored)
            .map(|a| {
                let id = a.preset.as_deref().unwrap_or(&a.name);
                let platform = self
                    .import_scan
                    .as_ref()
                    .and_then(|scan| scan.platforms.iter().find(|p| p.platform == id));
                (a, platform)
            })
    }

    pub fn onboard_syncable(&self) -> impl Iterator<Item = &str> {
        self.onboard_sources()
            .filter_map(|(_, p)| p.filter(|p| p.scannable).map(|p| p.platform.as_str()))
    }

    pub fn onboard_step_done(&self) -> bool {
        match self.onboard_step {
            0 => self.onboard_model_done(),
            1 => true,
            2 => self.onboard_sources().any(|(a, _)| a.enabled),
            _ => {
                self.onboard_syncable().next().is_none()
                    || (role_value(self, "embedding").is_some()
                        && self
                            .onboard_syncable()
                            .any(|id| self.onboard_sync_pick.iter().any(|v| v == id)))
            }
        }
    }

    pub fn onboard_toggle_sync(&mut self, id: &str) {
        if self.onboard_busy || !self.onboard_syncable().any(|p| p == id) {
            return;
        }
        if let Some(i) = self.onboard_sync_pick.iter().position(|p| p == id) {
            self.onboard_sync_pick.remove(i);
        } else {
            self.onboard_sync_pick.push(id.to_owned());
        }
    }

    pub fn onboard_next(&mut self) {
        if !self.onboard_busy && self.onboard_step_done() {
            self.onboard_skipped[self.onboard_step as usize] = false;
            self.onboard_advance(false);
        }
    }

    pub fn onboard_skip(&mut self) {
        if self.onboard_step >= 2 && !self.onboard_busy && !self.onboard_step_done() {
            self.onboard_skipped[self.onboard_step as usize] = true;
            self.onboard_advance(true);
        }
    }

    fn onboard_advance(&mut self, skip: bool) {
        self.onboard_status = None;
        self.onboard_vendor_menu = None;
        self.role_picker = None;
        if self.onboard_step == 2 {
            self.onboard_busy = self.dispatch(Action::ScanOnboard { advance: true });
            if self.onboard_busy {
                return;
            }
        }
        if self.onboard_step + 1 < self.onboard_steps() {
            self.onboard_step += 1;
        } else if skip {
            self.complete_onboard();
        } else {
            let platforms: Vec<_> = if self.onboard_step == 3 {
                self.onboard_sync_pick
                    .iter()
                    .filter(|id| self.onboard_syncable().any(|p| p == *id))
                    .cloned()
                    .collect()
            } else {
                Vec::new()
            };
            self.import_starting = !platforms.is_empty();
            self.onboard_busy = self.dispatch(Action::FinishOnboard { platforms });
            if !self.onboard_busy && self.connection == Connection::Demo {
                self.import_starting = false;
                self.close_onboard();
            }
        }
    }

    pub fn onboard_back(&mut self) {
        if !self.onboard_busy {
            self.onboard_step = self.onboard_step.saturating_sub(1);
            self.onboard_status = None;
            self.onboard_vendor_menu = None;
            self.role_picker = None;
        }
    }

    pub fn onboard_web_key(&mut self, tool: &str) -> &mut TextEdit {
        if tool == "web_search" {
            &mut self.onboard_search_key
        } else {
            &mut self.onboard_fetch_key
        }
    }

    pub fn onboard_vendor(&mut self, tool: &'static str, vendor: &str) {
        self.onboard_vendor_menu = None;
        if self.ext_busy || web_vendor(self, tool) == vendor {
            return;
        }
        self.onboard_status = None;
        *self.onboard_web_key(tool) = TextEdit::new("");
        self.submit_web_vendor(tool, vendor);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_run_loads_only_visible_steps_and_search_is_optional() {
        let mut state = State::default();
        let (send, mut actions) = tokio::sync::mpsc::unbounded_channel();
        state.connection = Connection::Online;
        state.commands = Some(send);
        state.open_onboard();
        assert_eq!(state.onboard_steps(), 2);
        assert!(matches!(actions.try_recv(), Ok(Action::LoadRoles)));
        assert!(actions.try_recv().is_err());
        state.onboard_next();
        state.onboard_skip();
        assert_eq!(state.onboard_step, 0);
        state.onboard_step = 1;
        assert!(state.onboard_step_done());
        state.onboard_next();
        assert!(
            matches!(actions.try_recv(),Ok(Action::FinishOnboard{platforms}) if platforms.is_empty())
        );
        state.apply(Update::OnboardDone, &mut Tx::default());
        assert!(!state.onboard_open);
        assert!(matches!(actions.try_recv(), Ok(Action::LoadImportStatus)));
    }

    #[test]
    fn agent_skip_rescans_and_sync_requires_selection_and_embedding() {
        let mut state = State::default();
        let (send, mut actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(send);
        state.onboard_full = true;
        state.onboard_open = true;
        state.onboard_step = 2;
        state.extagents_rows = Some(
            serde_json::from_value(serde_json::json!([
                {"name":"own","own":true,"enabled":true},
                {"name":"missing","kind":"cli","probe_status":"missing"},
                {"name":"Local","preset":"local","kind":"cli","probe_status":"ok"}
            ]))
            .unwrap(),
        );
        assert!(!state.onboard_step_done());
        state.onboard_skip();
        assert!(matches!(
            actions.try_recv(),
            Ok(Action::ScanOnboard { advance: true })
        ));
        assert!(state.onboard_busy);
        let scan = serde_json::from_value(serde_json::json!({"platforms":[
            {"platform":"local","scannable":true},
            {"platform":"other","scannable":true}
        ]}))
        .unwrap();
        state.apply(
            Update::OnboardScan {
                scan,
                advance: true,
            },
            &mut Tx::default(),
        );
        assert_eq!(state.onboard_step, 3);
        assert!(state.onboard_skipped[2]);
        state.onboard_toggle_sync("other");
        state.onboard_toggle_sync("local");
        assert!(!state.onboard_step_done());
        state.everos_roles = Some(
            serde_json::from_value(serde_json::json!({"sections":{"embedding":{"model":"embed"}}}))
                .unwrap(),
        );
        assert!(state.onboard_step_done());
        state.onboard_next();
        assert!(
            matches!(actions.try_recv(),Ok(Action::FinishOnboard{platforms}) if platforms==["local"])
        );
        state.apply(Update::OnboardRefused("No data".into()), &mut Tx::default());
        assert_eq!(state.onboard_status.as_deref(), Some("No data"));
        assert!(!state.import_starting && !state.onboard_busy && state.onboard_open);
        state.onboard_back();
        assert_eq!(state.onboard_step, 2);
        assert!(state.onboard_status.is_none());
    }
}
