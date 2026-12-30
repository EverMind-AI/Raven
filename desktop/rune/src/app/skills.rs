//! Skills, Skillhub, tools, MCP servers and plugin actions.

use super::*;

impl State {
    pub fn open_skills(&mut self) {
        self.nav_drawer_open = false;
        self.rail_more_open = false;
        self.skills_open = true;
        self.close_hub_sort_menu();
        self.browser_open = false;
        self.settings_open = false;
        self.workspace_open = false;
        self.tasks_open = false;
        self.dag_open = false;
        self.memory_open = false;
        self.knowledge_open = false;
        self.subagents_open = false;
        self.extagents_open = false;
        self.trajectory_open = false;
        self.project_menu_open = false;
        self.picker_owner = None;
        self.project_browser_open = false;
        self.project_browser_error = None;
        self.project_picking = false;
        self.project_show_drives = false;
        self.project_use_after_browse = None;
        self.skill_detail_open = false;
        self.skill_detail_busy = false;
        self.tool_detail_open = false;
        self.tool_detail_name.clear();
        self.plugin_detail_open = false;
        self.plugin_detail_name.clear();
        self.mcp_detail_open = false;
        self.mcp_detail_busy = false;
        self.mcp_detail_name.clear();
        self.mcp_detail = None;
        self.mcp_field_inputs.clear();
        self.hub_detail_id.clear();
        self.hub_detail = None;
        self.hub_detail_busy = false;
        self.hub_install_id.clear();
        self.hub_install_err = None;
        self.hub_install_conflict = false;
        self.hub_remove_ask = None;
        self.web_key_input = TextEdit::new("");
        self.role_picker = None;
        self.load_ext();
        if let Some(dir) = self.effective_project_dir() {
            self.load_project_skills(&dir);
        }
        self.load_packages();
    }

    pub(super) fn escape_skills(&mut self) {
        if self.project_menu_open {
            self.close_project_picker();
        } else if self.hub_remove_ask.is_some() {
            self.cancel_remove_hub_skill();
        } else if !self.hub_install_id.is_empty() {
            self.close_hub_install();
        } else if !self.hub_detail_id.is_empty() {
            self.close_hub_detail();
        } else if self.skill_uninstall_confirm {
            self.cancel_uninstall_skill();
        } else if self.skill_detail_open {
            self.close_skill_detail();
        } else if self.tool_detail_open {
            self.close_tool_detail();
        } else if self.plugin_detail_open {
            self.close_plugin_detail();
        } else if self.mcp_detail_open {
            self.close_mcp_detail();
        } else if self.hub_sort_open {
            self.close_hub_sort_menu();
        } else {
            self.close_skills();
        }
    }

    pub fn close_skills(&mut self) {
        self.skills_open = false;
        self.close_hub_sort_menu();
        self.ext_busy = false;
        self.project_busy = false;
        self.project_menu_open = false;
        self.picker_owner = None;
        self.project_browser_open = false;
        self.project_browser_busy = false;
        self.project_browser_error = None;
        self.project_picking = false;
        self.project_show_drives = false;
        self.project_use_after_browse = None;
        self.mcp_detail_open = false;
        self.mcp_detail_busy = false;
        self.mcp_detail_name.clear();
        self.mcp_detail = None;
        self.mcp_field_inputs.clear();
        self.tool_detail_open = false;
        self.tool_detail_name.clear();
        self.plugin_detail_open = false;
        self.plugin_detail_name.clear();
        self.skill_detail_open = false;
        self.skill_detail_busy = false;
        self.skill_detail_name.clear();
        self.skill_detail_project = None;
        self.skill_uninstall_confirm = false;
        self.skill_uninstall_busy = false;
        self.hub_query_due = None;
        self.hub_detail_id.clear();
        self.hub_detail = None;
        self.hub_detail_busy = false;
        self.hub_install_id.clear();
        self.hub_install_err = None;
        self.hub_install_conflict = false;
        self.hub_remove_ask = None;
        self.hub_install_busy = false;
        self.hub_remove_busy = false;
        self.web_key_input = TextEdit::new("");
        self.role_picker = None;
        self.ext_auth_urls.clear();
    }

    pub(super) fn load_ext(&mut self) {
        if self.ext_busy {
            return;
        }
        self.ext_busy = self.dispatch(Action::LoadExt);
    }

    /// The project folder the Skills tab inspects: the folder the reader
    /// chose, or the open conversation's own folder when they have not.
    pub fn effective_project_dir(&self) -> Option<String> {
        if let Some(dir) = self
            .project_dir
            .as_deref()
            .map(str::trim)
            .filter(|dir| !dir.is_empty())
        {
            return Some(dir.to_owned());
        }
        self.selected
            .as_ref()
            .and_then(|session| session.workdir.as_deref())
            .map(str::trim)
            .filter(|dir| !dir.is_empty())
            .map(str::to_owned)
    }

    pub fn close_project_picker(&mut self) {
        if !self.project_menu_open && self.picker_owner.is_none() {
            return;
        }
        self.project_menu_open = false;
        self.picker_owner = None;
        self.project_browser_open = false;
        self.project_browser_error = None;
        self.project_picking = false;
        self.project_show_drives = false;
    }

    /// Point the project section at a folder, or at the open conversation's
    /// folder when `dir` is empty.
    pub fn select_project_dir(&mut self, dir: Option<String>) {
        let owner = self.picker_owner;
        self.project_menu_open = false;
        self.picker_owner = None;
        self.project_browser_open = false;
        self.project_browser = None;
        self.project_browser_error = None;
        self.project_picking = false;
        self.project_show_drives = false;
        self.project_use_after_browse = None;
        if owner == Some(ProjectPickerOwner::Workdir) {
            let picked = dir.and_then(|dir| {
                let trimmed = dir.trim().to_owned();
                (!trimmed.is_empty()).then_some(trimmed)
            });
            if self.draft.is_some() {
                self.set_draft_workdir(picked);
            } else {
                self.new_session_in(picked);
            }
            return;
        }
        self.project_dir = dir.and_then(|dir| {
            let trimmed = dir.trim().to_owned();
            (!trimmed.is_empty()).then_some(trimmed)
        });
        match self.project_dir.clone() {
            Some(dir) => self.save_pref(PREFS_PROJECT_DIR, &dir),
            None => self.remove_pref(PREFS_PROJECT_DIR),
        }
        self.project_reply = None;
        self.project_error = None;
        self.project_unsupported = false;
        if let Some(effective) = self.effective_project_dir() {
            self.load_project_skills(&effective);
        }
    }

    pub fn toggle_picker(&mut self, owner: ProjectPickerOwner) {
        if self.project_menu_open && self.picker_owner == Some(owner) {
            self.close_project_picker();
        } else {
            self.project_menu_open = true;
            self.picker_owner = Some(owner);
            self.project_browser_open = false;
            self.project_browser_error = None;
            self.project_show_drives = false;
        }
    }

    pub fn toggle_project_menu(&mut self) {
        self.toggle_picker(ProjectPickerOwner::All);
    }

    /// Open the folder browser at the folder the reader is looking at, or
    /// at the home folder when none is chosen yet.
    pub fn open_project_browser(&mut self) {
        let owner = self.picker_owner.unwrap_or(ProjectPickerOwner::All);
        self.project_menu_open = true;
        self.picker_owner = Some(owner);
        self.project_browser_open = true;
        self.project_browser_error = None;
        let start = self
            .project_dir
            .clone()
            .or_else(|| self.effective_project_dir());
        self.browse_project_dir(start);
    }

    /// Leave the browser and go back to the recent-folder menu.
    pub fn back_project_menu(&mut self) {
        self.project_browser_open = false;
        self.project_browser_busy = false;
        self.project_browser_error = None;
    }

    /// Walk one directory of the folder browser; `None` asks for the home
    /// folder.
    pub fn browse_project_dir(&mut self, path: Option<String>) {
        let owner = self.picker_owner.unwrap_or(ProjectPickerOwner::All);
        self.browse_project_dir_for(path, owner);
    }

    pub fn browse_project_dir_for_owner(
        &mut self,
        path: Option<String>,
        owner: ProjectPickerOwner,
    ) {
        self.browse_project_dir_for(path, owner);
    }

    fn browse_project_dir_for(&mut self, path: Option<String>, owner: ProjectPickerOwner) {
        if self.project_browser_busy {
            return;
        }
        self.project_menu_open = true;
        self.picker_owner = Some(owner);
        self.project_browser_open = true;
        self.project_show_drives = false;
        self.project_browser_error = None;
        if self.connection == Connection::Demo {
            let listing = Self::demo_dirs(path.as_deref());
            self.project_path_input = TextEdit::new(listing.path.clone());
            self.project_browser = Some(listing);
            self.project_browser_busy = false;
            return;
        }
        self.project_browser_busy = true;
        if !self.dispatch(Action::LoadProjectDirs { path }) {
            self.project_browser_busy = false;
            if owner == ProjectPickerOwner::Workdir {
                self.project_browser_error = Some(
                    crate::i18n::shared("gui.wd.not_live")
                        .unwrap_or_else(|| "Browsing folders needs a running gateway".into()),
                );
            }
        }
    }

    /// Choose a project folder, through the host's own dialog where it has
    /// one and the in-page browser otherwise.
    pub fn choose_project_folder(&mut self, owner: ProjectPickerOwner) {
        if self.project_picking {
            return;
        }
        if self.folder_dialog && self.connection != Connection::Demo {
            self.project_picking = true;
            self.project_browser_error = None;
            if !self.dispatch(Action::PickProjectDir) {
                self.project_picking = false;
                self.project_browser_error = Some(if owner == ProjectPickerOwner::Workdir {
                    crate::i18n::shared("gui.wd.not_live")
                        .unwrap_or_else(|| "Browsing folders needs a running gateway".into())
                } else {
                    crate::i18n::shared_fill(
                        "gui.skillsTools.skills.project_browse_unavailable",
                        &[],
                    )
                });
            }
            return;
        }
        let start = self
            .project_dir
            .clone()
            .or_else(|| self.effective_project_dir());
        self.browse_project_dir_for(start, owner);
    }

    /// Open the in-page folder browser over the draft's workspace, for a
    /// host whose folders are not picked through a native dialog.
    pub fn open_workdir_browser(&mut self) {
        self.project_menu_open = true;
        self.picker_owner = Some(ProjectPickerOwner::Workdir);
        self.project_browser_open = true;
        self.project_browser_error = None;
        self.project_show_drives = false;
        let start = self.draft.as_ref().and_then(|draft| draft.workdir.clone());
        self.browse_project_dir_for(start, ProjectPickerOwner::Workdir);
    }

    /// Walk to the path typed into the folder browser.
    pub fn go_project_path(&mut self) {
        let typed = self.project_path_input.text.trim().to_owned();
        if typed.is_empty() {
            return;
        }
        let owner = self.picker_owner.unwrap_or(ProjectPickerOwner::All);
        self.browse_project_dir_for(Some(typed), owner);
    }

    /// Use the directory the folder browser is standing in.
    pub fn use_project_folder(&mut self) {
        let Some(listing) = self.project_browser.as_ref() else {
            return;
        };
        let typed = self.project_path_input.text.trim().to_owned();
        if !typed.is_empty() && typed != listing.path {
            self.project_use_after_browse = Some(typed.clone());
            let owner = self.picker_owner.unwrap_or(ProjectPickerOwner::All);
            self.browse_project_dir_for(Some(typed), owner);
            return;
        }
        if !listing.ok {
            return;
        }
        let path = listing.path.clone();
        self.select_project_dir(Some(path));
    }

    fn load_project_skills(&mut self, dir: &str) {
        if self.project_busy {
            return;
        }
        self.project_error = None;
        if self.connection == Connection::Demo {
            self.project_reply = Some(Self::demo_project_reply(dir));
            self.project_busy = false;
            return;
        }
        self.project_busy = true;
        if !self.dispatch(Action::LoadProjectSkills {
            dir: dir.to_owned(),
        }) {
            self.project_busy = false;
        }
    }

    pub fn set_skills_tab(&mut self, tab: SkillsTab) {
        if self.skills_tab != tab {
            self.close_hub_sort_menu();
            self.close_project_picker();
            self.close_skill_detail();
            self.close_tool_detail();
            self.close_mcp_detail();
            self.close_plugin_detail();
            self.close_hub_detail();
            self.close_hub_install();
            self.hub_remove_ask = None;
        }
        self.skills_tab = tab;
        if tab != SkillsTab::Skills && self.ext_tools.is_empty() && self.ext_mcp.is_empty() {
            self.load_ext();
        }
        if tab == SkillsTab::Plugins && !self.ext_packages_loaded && !self.ext_packages_busy {
            self.load_packages();
        }
    }

    pub fn set_skill_filter(&mut self, filter: SkillFilter) {
        self.skill_filter = filter;
    }

    pub fn set_skills_view(&mut self, view: SkillsView) {
        if self.skills_view == view {
            return;
        }
        self.close_project_picker();
        self.hub_query_due = None;
        self.hub_query_seen = self.hub_query.text.clone();
        self.hub_detail_id.clear();
        self.hub_detail = None;
        self.hub_detail_busy = false;
        self.hub_install_id.clear();
        self.hub_install_err = None;
        self.hub_install_conflict = false;
        self.hub_overwrite = false;
        self.hub_enable = true;
        self.hub_remove_ask = None;
        self.hub_sort_open = false;
        self.skills_view = view;
        if view != SkillsView::Hub {
            return;
        }
        if !self.hub_loaded {
            self.hub_load(false);
        } else {
            self.hub_stats_load();
        }
    }

    /// The Agent Plugin packages the host can see.
    fn load_packages(&mut self) {
        if self.ext_packages_busy {
            return;
        }
        self.ext_packages_busy = self.dispatch(Action::LoadPackages);
    }

    /// Open the detail of a skill: its metadata and the body of its SKILL.md.
    pub fn open_skill_detail(&mut self, name: &str, project_dir: Option<&str>) {
        if self.skill_detail_busy {
            return;
        }
        self.close_project_picker();
        self.skill_detail_open = true;
        self.skill_detail_name = name.to_owned();
        self.skill_detail_project = project_dir.map(str::to_owned);
        self.skill_uninstall_confirm = false;
        self.skill_uninstall_busy = false;
        self.skill_detail_busy = true;
        self.skill_detail = None;
        if self.connection == Connection::Demo {
            self.skill_detail = Some(Self::demo_skill_detail(name, project_dir));
            self.skill_detail_busy = false;
            return;
        }
        self.skill_detail_busy = self.dispatch(Action::InspectSkill {
            name: name.to_owned(),
            project_dir: project_dir.map(str::to_owned),
        });
    }

    pub fn close_skill_detail(&mut self) {
        self.skill_detail_open = false;
        self.skill_detail_busy = false;
        self.skill_detail_name.clear();
        self.skill_detail_project = None;
        self.skill_uninstall_confirm = false;
        self.skill_uninstall_busy = false;
    }

    /// Ask before removing a hub-installed skill: the removal deletes the
    /// skill's whole directory, so it takes a second press.
    pub fn ask_uninstall_skill(&mut self) {
        self.skill_uninstall_confirm = true;
    }

    pub fn cancel_uninstall_skill(&mut self) {
        self.skill_uninstall_confirm = false;
    }

    pub fn confirm_uninstall_skill(&mut self) {
        if self.skill_uninstall_busy {
            return;
        }
        let declared = self
            .skill_detail
            .as_ref()
            .map(|detail| detail.info.name.clone())
            .unwrap_or_default();
        let path = self
            .skill_detail
            .as_ref()
            .map(|detail| detail.info.path.clone())
            .unwrap_or_default();
        let dir_name = skill_dir_name(&path);
        let name = if !dir_name.is_empty() {
            dir_name
        } else if !declared.is_empty() {
            declared
        } else {
            self.skill_detail_name.clone()
        };
        if name.is_empty() {
            return;
        }
        if !skill_name_allowed(&name) {
            self.skill_uninstall_busy = false;
            self.error = Some("That skill name cannot be removed.".into());
            return;
        }
        self.skill_uninstall_busy = true;
        if !self.dispatch(Action::UninstallSkill { name }) {
            self.skill_uninstall_busy = false;
        }
    }

    pub fn poll_skills(&mut self, seconds: f64, tx: &mut Tx) -> bool {
        if !self.skills_open || self.skills_tab != SkillsTab::Skills {
            return false;
        }
        if self.skills_view != SkillsView::Hub {
            return false;
        }
        let mut active = false;
        if self.hub_query.text != self.hub_query_seen {
            self.hub_query_seen = self.hub_query.text.clone();
            self.hub_query_due = Some(seconds + 0.28);
            active = true;
        }
        if let Some(due) = self.hub_query_due {
            if seconds >= due {
                self.hub_query_due = None;
                self.hub_load(false);
            } else {
                tx.wake_after_key(
                    rune::WakeKey::new(7),
                    std::time::Duration::from_secs_f64((due - seconds).max(0.016)),
                );
            }
            active = true;
        }
        active
    }

    pub fn hub_category(&mut self, category: &str) {
        self.hub_cat = category.to_owned();
        self.hub_query_due = None;
        self.hub_sort_open = false;
        self.hub_load(false);
    }

    pub fn hub_reset(&mut self) {
        self.hub_query = TextEdit::new("");
        self.hub_query_seen.clear();
        self.hub_query_due = None;
        self.hub_cat.clear();
        self.hub_sort_open = false;
        self.hub_load(false);
    }

    pub fn hub_sort_by(&mut self, sort: HubSort) {
        self.hub_sort = sort;
        self.hub_sort_open = false;
    }

    pub fn toggle_hub_sort_menu(&mut self) {
        self.hub_sort_open = !self.hub_sort_open;
    }

    pub fn close_hub_sort_menu(&mut self) {
        self.hub_sort_open = false;
    }

    pub fn picker_drives(&mut self) {
        self.project_show_drives = true;
        self.project_browser_error = None;
    }

    pub fn picker_back(&mut self) {
        if self.project_show_drives {
            self.project_show_drives = false;
            self.project_browser_error = None;
            return;
        }
        self.back_project_menu();
    }

    pub fn hub_load(&mut self, more: bool) {
        if more && self.hub_loading {
            return;
        }
        self.hub_sort_open = false;
        let page = if more { self.hub_page + 1 } else { 1 };
        self.hub_epoch += 1;
        let epoch = self.hub_epoch;
        self.hub_loading = true;
        self.hub_err = None;
        if !more {
            self.hub_items.clear();
            self.hub_page = 1;
            self.hub_more = false;
        }
        if self.connection == Connection::Demo {
            let answer = Self::demo_hub_search(self.hub_query.text.trim(), &self.hub_cat, page, 8);
            self.apply(
                Update::HubSearch {
                    epoch,
                    more,
                    page,
                    answer: Some(answer),
                    error: None,
                },
                &mut Tx::default(),
            );
            return;
        }
        let sent = self.dispatch(Action::HubSearch {
            query: self.hub_query.text.trim().to_owned(),
            category: self.hub_cat.clone(),
            page,
            limit: 8,
            epoch,
            more,
        });
        if !sent {
            self.hub_loading = false;
            self.hub_loaded = true;
            self.hub_err = Some("The gateway worker is unavailable.".into());
        }
    }

    pub fn hub_stats_load(&mut self) {
        if self.connection == Connection::Demo {
            self.hub_stats = Some(Self::demo_hub_stats());
            return;
        }
        self.hub_stats_epoch += 1;
        let epoch = self.hub_stats_epoch;
        let _ = self.dispatch(Action::HubStats { epoch });
    }

    pub(super) fn invalidate_shelf(&mut self) {
        self.hub_query_due = None;
        self.hub_query_seen = self.hub_query.text.clone();
        self.hub_epoch += 1;
        self.close_hub_detail();
        self.hub_loaded = false;
        self.hub_loading = false;
        self.hub_items.clear();
        self.hub_page = 1;
        self.hub_more = false;
        self.hub_total = 0;
        self.hub_err = None;
    }

    pub fn open_hub_detail(&mut self, id: &str) {
        self.close_project_picker();
        self.hub_detail_epoch += 1;
        let epoch = self.hub_detail_epoch;
        self.hub_detail_id = id.to_owned();
        self.hub_detail = None;
        self.hub_detail_busy = true;
        if self.connection == Connection::Demo {
            let item = self
                .hub_items
                .iter()
                .find(|item| item.id == id)
                .cloned()
                .or_else(|| {
                    Self::demo_hub_items()
                        .into_iter()
                        .find(|item| item.id == id)
                });
            self.hub_detail = item.as_ref().map(Self::demo_hub_detail);
            self.hub_detail_busy = false;
            return;
        }
        if !self.dispatch(Action::HubDetail {
            id: id.to_owned(),
            epoch,
        }) {
            self.hub_detail_id.clear();
            self.hub_detail_busy = false;
            self.ext_status = Some("The gateway worker is unavailable.".into());
        }
    }

    pub fn close_hub_detail(&mut self) {
        self.hub_detail_epoch += 1;
        self.hub_detail_id.clear();
        self.hub_detail = None;
        self.hub_detail_busy = false;
    }

    pub fn open_hub_install(&mut self, id: &str, scope: Option<HubScope>) {
        self.close_project_picker();
        let wanted = scope.unwrap_or(self.hub_scope);
        self.hub_install_id = id.to_owned();
        self.hub_detail_id.clear();
        self.hub_overwrite = false;
        self.hub_enable = true;
        self.hub_install_err = None;
        self.hub_install_conflict = false;
        self.hub_scope = if wanted == HubScope::Project && self.effective_project_dir().is_some() {
            HubScope::Project
        } else {
            HubScope::Global
        };
    }

    pub fn close_hub_install(&mut self) {
        self.close_project_picker();
        self.hub_install_id.clear();
        self.hub_install_err = None;
        self.hub_install_conflict = false;
        self.hub_overwrite = false;
        self.hub_enable = true;
    }

    pub fn choose_hub_scope(&mut self, scope: HubScope) {
        if scope == HubScope::Project && self.effective_project_dir().is_none() {
            return;
        }
        self.hub_scope = scope;
        self.hub_overwrite = false;
        self.hub_install_conflict = false;
    }

    pub fn set_hub_overwrite(&mut self, on: bool) {
        self.hub_overwrite = on;
    }

    pub fn set_hub_enable(&mut self, on: bool) {
        self.hub_enable = on;
    }

    pub fn hub_install_item(&self) -> Option<HubItem> {
        let id = self.hub_install_id.as_str();
        if id.is_empty() {
            return None;
        }
        self.hub_items
            .iter()
            .find(|item| item.id == id)
            .cloned()
            .or_else(|| {
                self.hub_detail
                    .as_ref()
                    .filter(|detail| detail.item.id == id)
                    .map(|detail| detail.item.clone())
            })
    }

    pub fn hub_copies_for(&self, item: &HubItem) -> HubCopies {
        let windows = self.host_platform == "windows";
        let dir = self.effective_project_dir();
        let rows: &[ExtSkill] = self
            .project_reply
            .as_ref()
            .map(|reply| reply.project_skills.as_slice())
            .unwrap_or(&[]);
        hub_copies(item, rows, dir.as_deref(), windows)
    }

    pub fn hub_conflict_for(&self, item: &HubItem, scope: HubScope, copies: &HubCopies) -> bool {
        let windows = self.host_platform == "windows";
        let names = global_skill_names(&self.ext_skills, windows);
        hub_conflict(item, scope, copies, &names, windows)
    }

    pub fn install_hub_skill(&mut self, enable: bool) {
        if self.hub_install_busy {
            return;
        }
        let Some(item) = self.hub_install_item() else {
            return;
        };
        let dir = self.effective_project_dir();
        if self.hub_scope == HubScope::Project && dir.is_none() {
            return;
        }
        let scope = match self.hub_scope {
            HubScope::Global => "global",
            HubScope::Project => "project",
        };
        self.hub_install_err = None;
        self.hub_install_busy = true;
        if self.connection == Connection::Demo {
            let dir_name = hub_dir_name(&item.name);
            let result = HubInstallResult {
                name: dir_name.clone(),
                path: if scope == "project" {
                    format!(
                        "{}/.agents/skills/{dir_name}",
                        dir.clone().unwrap_or_default()
                    )
                } else {
                    format!("~/.raven/workspace/skills/{dir_name}")
                },
                files: vec!["SKILL.md".into()],
                skipped: Vec::new(),
                replaced: false,
                size_bytes: 2048,
                install_count: 0,
                scope: scope.into(),
                skill_name: item.name.clone(),
            };
            self.apply(
                Update::HubInstalled {
                    item_id: item.id.clone(),
                    item_skill_id: item.skill_id.clone(),
                    result,
                    block_name: item.name.clone(),
                    enable,
                },
                &mut Tx::default(),
            );
            return;
        }
        let sent = self.dispatch(Action::HubInstall {
            id: item.id.clone(),
            skill_id: item.skill_id.clone(),
            name: item.name.clone(),
            scope: scope.into(),
            project_dir: if scope == "project" { dir } else { None },
            overwrite: self.hub_overwrite,
            enable,
        });
        if !sent {
            self.hub_install_busy = false;
            self.hub_install_err = Some("The gateway worker is unavailable.".into());
        }
    }

    pub fn ask_remove_hub_skill(&mut self, item: &HubItem, copies: &HubCopies) {
        self.hub_remove_ask = Some(HubRemoveAsk {
            item: item.clone(),
            copies: copies.clone(),
        });
    }

    pub fn cancel_remove_hub_skill(&mut self) {
        self.hub_remove_ask = None;
    }

    pub fn confirm_remove_hub_skill(&mut self) {
        if self.hub_remove_busy {
            return;
        }
        let Some(ask) = self.hub_remove_ask.take() else {
            return;
        };
        let global_name = if ask.item.installed_name.is_empty() {
            ask.item.name.clone()
        } else {
            ask.item.installed_name.clone()
        };
        let project_name = if ask.copies.project_name.is_empty() {
            ask.item.name.clone()
        } else {
            ask.copies.project_name.clone()
        };
        if ask.copies.global && !skill_name_allowed(&global_name) {
            self.ext_status = Some("That skill name cannot be removed.".into());
            return;
        }
        if ask.copies.project && !skill_name_allowed(&project_name) {
            self.ext_status = Some("That skill name cannot be removed.".into());
            return;
        }
        let dir = self.effective_project_dir();
        self.hub_remove_busy = true;
        if self.connection == Connection::Demo {
            self.apply(
                Update::HubRemoved {
                    item_id: ask.item.id.clone(),
                    item_name: ask.item.name.clone(),
                    removed_global: ask.copies.global,
                    removed_project: ask.copies.project,
                    error: None,
                },
                &mut Tx::default(),
            );
            return;
        }
        let sent = self.dispatch(Action::HubRemove {
            item_id: ask.item.id.clone(),
            item_name: ask.item.name.clone(),
            global_name,
            project_name,
            global: ask.copies.global,
            project: ask.copies.project,
            project_dir: if ask.copies.project { dir } else { None },
        });
        if !sent {
            self.hub_remove_busy = false;
            self.ext_status = Some("The gateway worker is unavailable.".into());
        }
    }

    pub(super) fn finish_pending_hub_removal(&mut self) {
        let Some(pending) = self.pending_hub_removal.take() else {
            return;
        };
        let global_gone = self
            .hub_items
            .iter()
            .find(|item| item.id == pending.item_id)
            .is_some_and(|item| !item.installed);
        let mut scopes: Vec<String> = Vec::new();
        if global_gone {
            scopes.push(hub_scope_label(HubScope::Global));
        }
        if pending.project_gone {
            scopes.push(hub_scope_label(HubScope::Project));
        }
        if scopes.is_empty() {
            return;
        }
        let joined = scopes.join(" + ");
        self.ext_status = Some(crate::i18n::shared_fill(
            "gui.skillsTools.hub.toast_removed",
            &[("name", &pending.item_name), ("scopes", &joined)],
        ));
    }

    pub fn open_skill_file(&mut self, file: &str) {
        let name = self
            .skill_detail
            .as_ref()
            .map(|detail| detail.info.name.as_str())
            .filter(|name| !name.is_empty())
            .unwrap_or(self.skill_detail_name.as_str())
            .to_owned();
        if name.is_empty() {
            return;
        }
        if !skill_file_allowed(file) {
            self.error = Some("That file is not inside the skill's folder.".into());
            return;
        }
        let _ = self.dispatch(Action::OpenSkillFile {
            name,
            file: file.to_owned(),
            project_dir: self.skill_detail_project.clone(),
        });
    }

    /// Switch a skill off, or back on.
    pub fn set_skill_blocked(&mut self, name: &str, blocked: bool, project_dir: Option<&str>) {
        if self.ext_busy {
            return;
        }
        self.ext_status = Some(if blocked {
            crate::i18n::fill("Blocking {name}...", &[("name", name)])
        } else {
            crate::i18n::fill("Unblocking {name}...", &[("name", name)])
        });
        self.ext_busy = self.dispatch(Action::SetSkillBlocked {
            name: name.to_owned(),
            blocked,
            project_dir: project_dir.map(str::to_owned),
        });
    }

    /// Switch Skill Hub search on or off.
    pub fn set_skill_hub(&mut self, enabled: bool) {
        if self.ext_busy {
            return;
        }
        if self.connection == Connection::Demo {
            self.skill_hub_on = enabled;
            return;
        }
        self.ext_status = Some(
            if enabled {
                "Turning on Skill Hub search..."
            } else {
                "Turning off Skill Hub search..."
            }
            .into(),
        );
        self.ext_busy = self.dispatch(Action::SetSkillHub { enabled });
    }

    /// Switch the runtime's offer of project skills on or off.
    pub fn set_project_skills(&mut self, enabled: bool) {
        if self.ext_busy {
            return;
        }
        if self.connection == Connection::Demo {
            self.project_skills_on = enabled;
            if let Some(reply) = self.project_reply.as_mut() {
                reply.project_skills_enabled = enabled;
            }
            return;
        }
        self.ext_status = Some(
            if enabled {
                "Turning on project skills..."
            } else {
                "Turning off project skills..."
            }
            .into(),
        );
        self.ext_busy = self.dispatch(Action::SetProjectSkills { enabled });
    }

    /// Put the Skill Hub lead-in in the composer and return to the
    /// conversation, so the reader finishes it with what they want.
    pub fn add_skill_prompt(&mut self, prompt: &str) {
        self.add_chat_prompt(prompt);
    }

    /// Put a lead-in in the composer and return to the conversation, so the
    /// reader finishes it with what they want.
    pub fn add_chat_prompt(&mut self, prompt: &str) {
        self.skills_open = false;
        self.skill_detail_open = false;
        self.tool_detail_open = false;
        self.tool_detail_name.clear();
        self.mcp_detail_open = false;
        self.plugin_detail_open = false;
        self.plugin_detail_name.clear();
        self.project_menu_open = false;
        let typed = self.composer.text.trim_end().to_owned();
        let lead = format!("{prompt}\n");
        let next = if typed.is_empty() {
            lead
        } else {
            format!("{typed}\n\n{lead}")
        };
        self.composer.replace_text_recorded(next);
    }

    /// Open a package's detail: what it brings, its problems and its MCP
    /// switch.
    pub fn open_plugin_detail(&mut self, name: &str) {
        self.plugin_detail_open = true;
        self.plugin_detail_name = name.to_owned();
    }

    pub fn close_plugin_detail(&mut self) {
        self.plugin_detail_open = false;
        self.plugin_detail_name.clear();
    }

    /// Allow or withhold the MCP servers of one package.
    pub fn set_package_mcp(&mut self, name: &str, enabled: bool) {
        if self.ext_packages_busy {
            return;
        }
        self.ext_status = Some(if enabled {
            crate::i18n::fill("Starting the servers of {name}...", &[("name", name)])
        } else {
            crate::i18n::fill("Stopping the servers of {name}...", &[("name", name)])
        });
        self.ext_packages_busy = self.dispatch(Action::SetPackageMcp {
            name: name.to_owned(),
            enabled,
        });
    }

    /// The tools the loop offers, minus the ones the reader switched off.
    /// A built-in tool carries a switch of its own, so its state comes from
    /// the server rather than from the disabled list.
    pub fn tool_enabled(&self, tool: &ExtTool) -> bool {
        if tool.builtin.unwrap_or(false) {
            return tool.enabled;
        }
        !self
            .ext_disabled_tools
            .iter()
            .any(|name| name == &tool.name)
    }

    pub fn toggle_tool(&mut self, name: &str, enabled: bool) {
        if self.ext_busy {
            return;
        }
        let mut disabled = self.ext_disabled_tools.clone();
        if enabled {
            disabled.retain(|tool| tool != name);
        } else if !disabled.iter().any(|tool| tool == name) {
            disabled.push(name.to_owned());
        }
        self.ext_status = Some(if enabled {
            crate::i18n::fill("Enabling {name}...", &[("name", name)])
        } else {
            crate::i18n::fill("Disabling {name}...", &[("name", name)])
        });
        self.ext_disabled_tools = disabled.clone();
        self.ext_busy = self.dispatch(Action::ToggleTool {
            name: name.to_owned(),
            enabled,
            disabled,
        });
    }

    /// Open a tool's configuration page: its switch, its description, and
    /// the vendor, key or model role it runs on.
    pub fn open_tool_detail(&mut self, name: &str) {
        self.tool_detail_open = true;
        self.tool_detail_name = name.to_owned();
        self.web_key_input = TextEdit::new("");
        self.web_vendor_menu_open = false;
        self.role_picker = None;
        if tool_role_of(name).is_some() {
            self.reload_roles();
        }
    }

    pub fn close_tool_detail(&mut self) {
        self.tool_detail_open = false;
        self.tool_detail_name.clear();
        self.web_key_input = TextEdit::new("");
        self.web_vendor_menu_open = false;
        self.role_picker = None;
    }

    pub fn set_tool_group(&mut self, group: &str) {
        self.tool_group = group.to_owned();
    }

    /// Choose the vendor a web tool runs on.
    pub fn submit_web_vendor(&mut self, tool: &str, vendor: &str) {
        if self.ext_busy {
            return;
        }
        self.ext_status = Some("Saving vendor...".into());
        self.ext_busy = self.dispatch(Action::SetWebVendor {
            tool: tool.to_owned(),
            vendor: vendor.to_owned(),
        });
        if self.ext_busy {
            self.web_key_input = TextEdit::new("");
        }
    }

    /// Save or clear the current vendor's API key for a web tool.
    pub fn submit_web_key(&mut self, tool: &str, clear: bool) {
        if self.ext_busy {
            return;
        }
        let vendor = web_vendor(self, tool);
        let value = if clear {
            String::new()
        } else if self.onboard_open {
            self.onboard_web_key(tool).text.trim().to_owned()
        } else {
            self.web_key_input.text.trim().to_owned()
        };
        if !clear && value.is_empty() {
            let said = crate::i18n::shared("gui.settings.tools.key_first")
                .unwrap_or_else(|| "Enter the key first".into());
            self.ext_status = Some(said.clone());
            if self.onboard_open {
                self.onboard_status = Some(said);
            }
            return;
        }
        let mut writes = Vec::new();
        if clear {
            let own = web_vendor_key_path(&vendor);
            if !config_text(&self.settings_raw, &own).is_empty() {
                writes.push((own, String::new()));
            }
            if let Some(legacy) = web_legacy_key_path(tool, &vendor)
                && !config_text(&self.settings_raw, legacy).is_empty()
            {
                writes.push((legacy.to_owned(), String::new()));
            }
            if writes.is_empty() {
                return;
            }
        } else {
            writes.push((web_vendor_key_path(&vendor), value));
        }
        self.ext_status = Some(if clear {
            "Clearing the key...".into()
        } else {
            "Saving the key...".into()
        });
        self.ext_busy = self.dispatch(Action::SetWebKeys {
            writes,
            cleared: clear,
        });
        if self.onboard_open && self.ext_busy {
            self.onboard_status = None;
        }
    }

    pub fn toggle_mcp(&mut self, name: &str, enabled: bool) {
        if self.ext_busy {
            return;
        }
        self.ext_status = Some(if enabled {
            crate::i18n::fill("Enabling {name}...", &[("name", name)])
        } else {
            crate::i18n::fill("Disabling {name}...", &[("name", name)])
        });
        self.ext_busy = self.dispatch(Action::ToggleMcp {
            name: name.to_owned(),
            enabled,
        });
    }

    pub fn retry_mcp(&mut self, name: &str) {
        if self.ext_busy {
            return;
        }
        self.ext_status = Some(crate::i18n::fill("Retrying {name}...", &[("name", name)]));
        self.ext_busy = self.dispatch(Action::RetryMcp {
            name: name.to_owned(),
        });
    }

    /// Open the sign-in page of a server that is waiting for one, or ask the
    /// server for that page when it has not parked on one yet.
    pub fn open_mcp_auth(&mut self, name: &str, tx: &mut Tx) {
        let url = self.ext_auth_urls.get(name).cloned().or_else(|| {
            self.ext_mcp
                .iter()
                .find(|server| server.name == name)
                .and_then(|server| server.auth_url.clone())
        });
        let Some(url) = url else {
            self.sign_in_mcp(name);
            return;
        };
        self.ext_auth_urls.remove(name);
        if let Err(error) = tx.open_url_then(&url, |s: &mut State, result, _| {
            if let Err(error) = result {
                s.ext_status = Some(crate::i18n::fill(
                    "Could not open the sign-in page: {error}",
                    &[("error", &error.to_string())],
                ));
            }
        }) {
            self.ext_status = Some(crate::i18n::fill(
                "Could not open the sign-in page: {error}",
                &[("error", &error.to_string())],
            ));
        }
    }

    /// Ask the server to start the sign-in of a server that needs one.
    pub fn sign_in_mcp(&mut self, name: &str) {
        if self.ext_busy {
            return;
        }
        self.ext_status = Some(crate::i18n::fill("Signing in {name}...", &[("name", name)]));
        self.ext_busy = self.dispatch(Action::SignInMcp {
            name: name.to_owned(),
        });
    }

    /// Open a server's detail: its live state, credential controls and what
    /// the catalogue knows about it.
    pub fn open_mcp_detail(&mut self, name: &str) {
        if self.mcp_detail_busy {
            return;
        }
        self.mcp_detail_open = true;
        self.mcp_detail_name = name.to_owned();
        self.mcp_detail = None;
        self.mcp_field_inputs.clear();
        if self.connection == Connection::Demo {
            self.mcp_detail = Some(Self::demo_mcp_detail());
            self.mcp_detail_busy = false;
            return;
        }
        self.mcp_detail_busy = true;
        if !self.dispatch(Action::LoadMcpDetail {
            name: name.to_owned(),
        }) {
            self.mcp_detail_busy = false;
        }
    }

    pub fn close_mcp_detail(&mut self) {
        self.mcp_detail_open = false;
        self.mcp_detail_busy = false;
        self.mcp_detail_name.clear();
        self.mcp_detail = None;
        self.mcp_field_inputs.clear();
    }

    /// Save or clear one credential field of an MCP server.
    pub fn submit_mcp_field(&mut self, name: &str, index: usize, clear: bool) {
        if self.ext_busy {
            return;
        }
        let Some(field) = self
            .mcp_detail
            .as_ref()
            .and_then(|detail| detail.fields.get(index))
            .cloned()
        else {
            return;
        };
        let value = if clear {
            String::new()
        } else {
            self.mcp_field_inputs
                .get(index)
                .map(|input| input.text.trim().to_owned())
                .unwrap_or_default()
        };
        if !clear && value.is_empty() {
            self.ext_status = Some("Enter the key first.".into());
            return;
        }
        let mut form = Map::new();
        form.insert(field.key.clone(), Value::String(value));
        self.ext_status = Some(if clear {
            crate::i18n::fill("Clearing {label}...", &[("label", field.label.as_str())])
        } else {
            crate::i18n::fill("Saving {label}...", &[("label", field.label.as_str())])
        });
        self.ext_busy = self.dispatch(Action::ConfigureMcp {
            name: name.to_owned(),
            form,
        });
    }

    /// Drop the stored credential of an OAuth server.
    pub fn revoke_mcp_auth(&mut self, name: &str) {
        if self.ext_busy {
            return;
        }
        self.ext_auth_urls.remove(name);
        self.ext_status = Some(crate::i18n::fill(
            "Revoking the credential of {name}...",
            &[("name", name)],
        ));
        self.ext_busy = self.dispatch(Action::RevokeMcpAuth {
            name: name.to_owned(),
        });
    }
}
