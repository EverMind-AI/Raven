//! Skill management, project selection and Skillhub state transitions.

use super::*;

#[test]
fn the_skill_prompt_keeps_a_draft_above_it() {
    let mut state = State::default();
    state.skills_open = true;
    state.composer = TextEdit::new("My notes");
    state.add_skill_prompt("Find a skill");
    assert_eq!(state.composer.text, "My notes\n\nFind a skill\n");
    assert!(!state.skills_open);
}

#[test]
fn an_empty_draft_takes_only_the_skill_prompt() {
    let mut state = State::default();
    state.add_skill_prompt("Find a skill");
    assert_eq!(state.composer.text, "Find a skill\n");
}

#[test]
fn the_project_folder_falls_back_to_the_open_conversation() {
    let mut state = State::default();
    let mut session = Session::new("s1".into(), "Work");
    session.workdir = Some("/tmp/project".into());
    state.selected = Some(session);
    assert_eq!(
        state.effective_project_dir().as_deref(),
        Some("/tmp/project")
    );
    state.project_dir = Some("/tmp/other".into());
    assert_eq!(state.effective_project_dir().as_deref(), Some("/tmp/other"));
    state.project_dir = Some("  ".into());
    assert_eq!(
        state.effective_project_dir().as_deref(),
        Some("/tmp/project")
    );
}

#[test]
fn choosing_a_project_folder_loads_its_skills() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.select_project_dir(Some("/tmp/other".into()));
    let action = actions.try_recv().expect("the load is dispatched");
    let Action::LoadProjectSkills { dir } = action else {
        panic!("the action loads project skills");
    };
    assert_eq!(dir, "/tmp/other");
    assert!(state.project_busy);
}

#[test]
fn the_hub_switch_writes_its_setting() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.set_skill_hub(true);
    let action = actions.try_recv().expect("the switch is dispatched");
    let Action::SetSkillHub { enabled } = action else {
        panic!("the action switches Skill Hub");
    };
    assert!(enabled);
}

#[test]
fn blocking_a_project_skill_carries_the_folder() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.set_skill_blocked("pdf-review", true, Some("/tmp/project"));
    let action = actions.try_recv().expect("the block is dispatched");
    let Action::SetSkillBlocked {
        name,
        blocked,
        project_dir,
    } = action
    else {
        panic!("the action blocks a skill");
    };
    assert_eq!(name, "pdf-review");
    assert!(blocked);
    assert_eq!(project_dir.as_deref(), Some("/tmp/project"));
}

#[test]
fn uninstalling_a_skill_asks_first_and_dispatches_it() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.skill_detail = Some(SkillDetail {
        info: crate::protocol::SkillDetailInfo {
            name: "pdf-review".into(),
            ..Default::default()
        },
    });
    state.ask_uninstall_skill();
    assert!(state.skill_uninstall_confirm);
    state.cancel_uninstall_skill();
    assert!(!state.skill_uninstall_confirm);
    state.confirm_uninstall_skill();
    let action = actions.try_recv().expect("the removal is dispatched");
    let Action::UninstallSkill { name } = action else {
        panic!("the action uninstalls a skill");
    };
    assert_eq!(name, "pdf-review");
    assert!(state.skill_uninstall_busy);
}

#[test]
fn opening_a_skill_file_carries_its_folder() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.skill_detail_name = "pdf-review".into();
    state.skill_detail_project = Some("/tmp/project".into());
    state.open_skill_file("notes.md");
    let action = actions.try_recv().expect("the open is dispatched");
    let Action::OpenSkillFile {
        name,
        file,
        project_dir,
    } = action
    else {
        panic!("the action opens a skill file");
    };
    assert_eq!(name, "pdf-review");
    assert_eq!(file, "notes.md");
    assert_eq!(project_dir.as_deref(), Some("/tmp/project"));
}

#[test]
fn a_skill_file_must_stay_inside_its_folder() {
    assert!(skill_file_allowed("SKILL.md"));
    assert!(skill_file_allowed("references/guide.md"));
    assert!(!skill_file_allowed("../secret.md"));
    assert!(!skill_file_allowed("references/../../secret.md"));
    assert!(!skill_file_allowed("/etc/passwd"));
    assert!(!skill_file_allowed("\\etc\\passwd"));
    assert!(!skill_file_allowed("C:\\secret.md"));
    assert!(!skill_file_allowed(".install-meta.json"));
    assert!(!skill_file_allowed(""));
    assert!(!skill_file_allowed("a//b"));
}

#[test]
fn a_skill_name_must_be_a_plain_name() {
    assert!(skill_name_allowed("pdf-review"));
    assert!(skill_name_allowed("notes_v2.1"));
    assert!(skill_name_allowed("bundle@1.0"));
    assert!(skill_name_allowed("pdf-review"));
    assert!(!skill_name_allowed("../evil"));
    assert!(!skill_name_allowed("a/b"));
    assert!(!skill_name_allowed("a\\b"));
    assert!(!skill_name_allowed(".hidden"));
    assert!(!skill_name_allowed("a..b"));
    assert!(!skill_name_allowed(""));
}

#[test]
fn a_traversal_file_is_never_dispatched() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.skill_detail_name = "pdf-review".into();
    state.open_skill_file("../secret.md");
    assert!(actions.try_recv().is_err(), "the traversal is refused");
    assert!(state.error.is_some());
}

#[test]
fn a_traversal_skill_name_is_never_uninstalled() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.skill_detail = Some(SkillDetail {
        info: crate::protocol::SkillDetailInfo {
            name: "../evil".into(),
            ..Default::default()
        },
    });
    state.confirm_uninstall_skill();
    assert!(actions.try_recv().is_err(), "the traversal is refused");
    assert!(!state.skill_uninstall_busy);
    assert!(state.error.is_some());
}

fn listing(path: &str, ok: bool) -> FsDirsReply {
    FsDirsReply {
        path: path.into(),
        parent: Some("/home".into()),
        home: "/home/me".into(),
        ok,
        roots: Vec::new(),
        entries: vec![crate::protocol::FsDirEntry {
            name: "work".into(),
            path: format!("{path}/work"),
            ok: true,
        }],
    }
}

#[test]
fn the_folder_browser_asks_for_the_home_folder_first() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.open_project_browser();
    let action = actions.try_recv().expect("the listing is asked for");
    let Action::LoadProjectDirs { path } = action else {
        panic!("the action lists folders");
    };
    assert!(path.is_none());
    assert!(state.project_menu_open);
    assert!(state.project_browser_open);
    assert!(state.project_browser_busy);
    state.apply(
        Update::ProjectDirs(Box::new(listing("/home/me", true))),
        &mut Tx::default(),
    );
    assert_eq!(state.project_path_input.text, "/home/me");
    assert!(!state.project_browser_busy);
    assert!(state.project_browser.is_some());
}

#[test]
fn using_the_browsed_folder_picks_it_and_loads_its_skills() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.project_browser = Some(listing("/home/me/work", true));
    state.project_menu_open = true;
    state.project_browser_open = true;
    state.use_project_folder();
    assert_eq!(state.project_dir.as_deref(), Some("/home/me/work"));
    assert!(!state.project_menu_open);
    assert!(!state.project_browser_open);
    let action = actions
        .try_recv()
        .expect("the project skills are asked for");
    let Action::LoadProjectSkills { dir } = action else {
        panic!("the action loads project skills");
    };
    assert_eq!(dir, "/home/me/work");
}

#[test]
fn a_folder_that_cannot_be_chosen_is_not_used() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.project_browser = Some(listing("/home/me", false));
    state.use_project_folder();
    assert!(state.project_dir.is_none());
    assert!(actions.try_recv().is_err());
}

#[test]
fn a_failed_listing_stays_in_the_browser_with_its_error() {
    let mut state = State::default();
    state.project_browser_open = true;
    state.project_browser_busy = true;
    state.apply(
        Update::ProjectDirsFailed("not a directory: /nope".into()),
        &mut Tx::default(),
    );
    assert!(!state.project_browser_busy);
    assert_eq!(
        state.project_browser_error.as_deref(),
        Some("not a directory: /nope")
    );
    state.back_project_menu();
    assert!(!state.project_browser_open);
    assert!(state.project_browser_error.is_none());
}

fn hub_item(id: &str, name: &str, installed: bool) -> HubItem {
    HubItem {
        id: id.into(),
        skill_id: id.into(),
        name: name.into(),
        installed,
        ..Default::default()
    }
}

fn project_skill(name: &str, path: &str, hub: bool, hub_id: &str) -> ExtSkill {
    ExtSkill {
        name: name.into(),
        description: String::new(),
        source: "project".into(),
        path: path.into(),
        always: false,
        hub,
        hub_id: hub_id.into(),
        blocked: false,
    }
}

#[test]
fn hub_names_are_sanitised_like_the_installer() {
    assert_eq!(hub_dir_name("My Skill!"), "MySkill");
    assert_eq!(hub_dir_name("  .dot-name_1  "), "dot-name_1");
    assert_eq!(hub_dir_name("..."), "skill");
    assert_eq!(hub_dir_name(""), "skill");
    assert_eq!(hub_dir_name("Stra\u{df}e"), "Stra\u{df}e");
    assert_eq!(hub_dir_name(&"a".repeat(100)).chars().count(), 80);
    assert_eq!(
        skill_dir_name("/x/skills/Stra\u{df}e/SKILL.md"),
        "Stra\u{df}e"
    );
    assert_eq!(skill_dir_name("/x/skills/Stra\u{df}e/"), "Stra\u{df}e");
    assert_eq!(
        skill_dir_name("C:\\repo\\.agents\\skills\\Demo\\SKILL.md"),
        "Demo"
    );
}

#[test]
fn hub_copies_read_project_ownership_and_conflicts() {
    let item = hub_item("sh-strasse", "Stra\u{df}e", false);
    let owned = project_skill(
        "Stra\u{df}e",
        "/work/raven/.agents/skills/Stra\u{df}e/SKILL.md",
        true,
        "sh-strasse",
    );
    let copies = hub_copies(&item, &[owned], Some("/work/raven"), false);
    assert_eq!(
        copies,
        HubCopies {
            global: false,
            project: true,
            project_name: "Stra\u{df}e".into(),
            project_conflict: false,
        }
    );
    let handmade = project_skill(
        "Stra\u{df}e",
        "/work/raven/.agents/skills/Stra\u{df}e/SKILL.md",
        false,
        "",
    );
    let clash = hub_copies(&item, &[handmade], Some("/work/raven"), false);
    assert!(!clash.project);
    assert!(clash.project_conflict);
    let ancestor = project_skill(
        "Stra\u{df}e",
        "/work/repo/.agents/skills/Stra\u{df}e/SKILL.md",
        true,
        "sh-strasse",
    );
    let nested = hub_copies(&item, &[ancestor], Some("/work/repo/packages/app"), false);
    assert!(!nested.project);
    assert!(!nested.project_conflict);
}

#[test]
fn hub_copies_fold_case_only_on_windows() {
    let item = hub_item("sh-demo", "demo-skill", false);
    let owned = project_skill(
        "Demo-Skill",
        "C:\\repo\\.agents\\skills\\Demo-Skill\\SKILL.md",
        true,
        "sh-demo",
    );
    let windows = hub_copies(&item, &[owned.clone()], Some("c:\\repo"), true);
    assert!(windows.project);
    assert_eq!(windows.project_name, "Demo-Skill");
    let posix = hub_copies(&item, &[owned], Some("c:\\repo"), false);
    assert!(!posix.project);
    let handmade = project_skill(
        "Demo-Skill",
        "c:\\repo\\.agents\\skills\\Demo-Skill\\SKILL.md",
        false,
        "",
    );
    assert!(hub_copies(&item, &[handmade.clone()], Some("c:\\repo"), true).project_conflict);
    assert!(!hub_copies(&item, &[handmade], Some("c:\\repo"), false).project_conflict);
}

#[test]
fn global_conflicts_only_count_workspace_skills() {
    let item = hub_item("sh-weather", "weather", false);
    let copies = hub_copies(&item, &[], None, false);
    let names = global_skill_names(
        &[
            ExtSkill {
                name: "weather".into(),
                description: String::new(),
                source: "builtin".into(),
                path: String::new(),
                always: false,
                hub: false,
                hub_id: String::new(),
                blocked: false,
            },
            ExtSkill {
                name: "weather".into(),
                description: String::new(),
                source: "hub".into(),
                path: String::new(),
                always: false,
                hub: false,
                hub_id: String::new(),
                blocked: false,
            },
        ],
        false,
    );
    assert!(!hub_conflict(
        &item,
        HubScope::Global,
        &copies,
        &names,
        false
    ));
    let names = global_skill_names(
        &[ExtSkill {
            name: "weather".into(),
            description: String::new(),
            source: "workspace".into(),
            path: String::new(),
            always: false,
            hub: false,
            hub_id: String::new(),
            blocked: false,
        }],
        false,
    );
    assert!(hub_conflict(
        &item,
        HubScope::Global,
        &copies,
        &names,
        false
    ));
    let sanitized = hub_item("sh-my-skill", "My Skill!", false);
    let copies = hub_copies(&sanitized, &[], None, false);
    let names = global_skill_names(
        &[ExtSkill {
            name: "MySkill".into(),
            description: String::new(),
            source: "workspace".into(),
            path: String::new(),
            always: false,
            hub: false,
            hub_id: String::new(),
            blocked: false,
        }],
        false,
    );
    assert!(hub_conflict(
        &sanitized,
        HubScope::Global,
        &copies,
        &names,
        false
    ));
}

#[test]
fn hub_helpers_format_and_strip_frontmatter() {
    assert_eq!(fmt_count(999), "999");
    assert_eq!(fmt_count(1200), "1.2k");
    assert_eq!(fmt_bytes(512), "512 B");
    assert_eq!(fmt_bytes(2048), "2.0 KB");
    assert_eq!(fmt_bytes(2 * 1024 * 1024), "2.0 MB");
    assert!(is_http_url("https://example.com/a"));
    assert!(is_http_url("HTTP://example.com"));
    assert!(!is_http_url("javascript:alert(1)"));
    assert!(!is_http_url("ftp://example.com"));
    assert_eq!(
        strip_frontmatter("---\nname: x\n---\n# Title\n"),
        "# Title\n"
    );
    assert_eq!(strip_frontmatter("---\r\nname: x\r\n---\r\nBody"), "Body");
    assert_eq!(strip_frontmatter("plain body"), "plain body");
    let mut rows = vec![
        HubItem {
            id: "a".into(),
            quality_score: 0.4,
            install_count: 10,
            ..Default::default()
        },
        HubItem {
            id: "b".into(),
            quality_score: 0.9,
            install_count: 5,
            ..Default::default()
        },
        HubItem {
            id: "c".into(),
            quality_score: 0.7,
            install_count: 50,
            ..Default::default()
        },
    ];
    assert_eq!(
        hub_sorted(&rows, HubSort::Rank)
            .iter()
            .map(|row| row.id.as_str())
            .collect::<Vec<_>>(),
        ["a", "b", "c"]
    );
    assert_eq!(
        hub_sorted(&rows, HubSort::Score)
            .iter()
            .map(|row| row.id.as_str())
            .collect::<Vec<_>>(),
        ["b", "c", "a"]
    );
    assert_eq!(
        hub_sorted(&rows, HubSort::Installs)
            .iter()
            .map(|row| row.id.as_str())
            .collect::<Vec<_>>(),
        ["c", "a", "b"]
    );
    let _ = &mut rows;
}

#[test]
fn typing_in_the_hub_search_debounces_into_one_request() {
    let mut state = State::default();
    state.connection = Connection::Online;
    state.skills_open = true;
    state.skills_tab = SkillsTab::Skills;
    state.skills_view = SkillsView::Hub;
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.hub_query = TextEdit::new("re");
    assert!(state.poll_skills(0.0, &mut Tx::default()));
    state.hub_query = TextEdit::new("review");
    assert!(state.poll_skills(0.1, &mut Tx::default()));
    assert!(actions.try_recv().is_err(), "the query waits for the delay");
    assert!(state.poll_skills(0.3, &mut Tx::default()));
    assert!(actions.try_recv().is_err());
    state.poll_skills(0.4, &mut Tx::default());
    let action = actions.try_recv().expect("the search is dispatched");
    let Action::HubSearch {
        query,
        category,
        page,
        limit,
        more,
        ..
    } = action
    else {
        panic!("the action searches the hub");
    };
    assert_eq!(query, "review");
    assert_eq!(category, "");
    assert_eq!((page, limit, more), (1, 8, false));
    assert!(state.hub_loading);
}

#[test]
fn opening_the_hub_view_loads_only_the_first_time() {
    let mut state = State::default();
    state.connection = Connection::Online;
    state.skills_open = true;
    state.skills_tab = SkillsTab::Skills;
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.set_skills_view(SkillsView::Hub);
    let action = actions.try_recv().expect("the shelf is loaded");
    assert!(matches!(
        action,
        Action::HubSearch {
            page: 1,
            limit: 8,
            ..
        }
    ));
    assert!(actions.try_recv().is_err(), "stats wait for the search");
    state.apply(
        Update::HubSearch {
            epoch: state.hub_epoch,
            more: false,
            page: 1,
            answer: Some(HubSearchResult {
                items: vec![hub_item("a", "a", false)],
                total: 1,
                page: 1,
                limit: 8,
                base_url: "https://skillhub.evermind.ai".into(),
            }),
            error: None,
        },
        &mut Tx::default(),
    );
    let stats = actions.try_recv().expect("stats are read after the search");
    assert!(matches!(stats, Action::HubStats { .. }));
    state.set_skills_view(SkillsView::All);
    state.set_skills_view(SkillsView::Hub);
    let action = actions
        .try_recv()
        .expect("the loaded shelf only refreshes stats");
    assert!(matches!(action, Action::HubStats { .. }));
}

#[test]
fn superseded_hub_answers_are_dropped_and_pages_append() {
    let mut state = State::default();
    state.hub_loading = true;
    state.hub_epoch = 2;
    state.hub_items = vec![hub_item("a", "a", false)];
    state.hub_page = 1;
    state.apply(
        Update::HubSearch {
            epoch: 1,
            more: true,
            page: 2,
            answer: Some(HubSearchResult {
                items: vec![hub_item("old", "old", false)],
                total: 99,
                ..Default::default()
            }),
            error: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.hub_items.len(), 1);
    state.apply(
        Update::HubSearch {
            epoch: 2,
            more: true,
            page: 2,
            answer: Some(HubSearchResult {
                items: vec![hub_item("b", "b", false)],
                total: 2,
                ..Default::default()
            }),
            error: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state
            .hub_items
            .iter()
            .map(|item| item.id.as_str())
            .collect::<Vec<_>>(),
        ["a", "b"]
    );
    assert_eq!(state.hub_page, 2);
    assert!(!state.hub_more);
    assert!(state.hub_loaded);
}

#[test]
fn install_dialog_resets_and_keeps_project_only_with_a_directory() {
    let mut state = State::default();
    state.project_dir = Some("/work/raven".into());
    state.hub_detail = Some(HubDetail {
        item: hub_item("sh-a", "A", false),
        ..Default::default()
    });
    state.open_hub_install("sh-a", Some(HubScope::Project));
    assert_eq!(state.hub_install_id, "sh-a");
    assert_eq!(state.hub_scope, HubScope::Project);
    assert_eq!(state.hub_detail_id, "");
    assert!(state.hub_detail.is_some());
    assert!(state.hub_enable);
    state.set_hub_enable(false);
    state.set_hub_overwrite(true);
    state.close_hub_install();
    assert!(state.hub_install_id.is_empty());
    assert!(state.hub_enable);
    assert!(!state.hub_overwrite);
    state.project_dir = None;
    state.selected = None;
    state.open_hub_install("sh-a", Some(HubScope::Project));
    assert_eq!(state.hub_scope, HubScope::Global);
}

#[test]
fn install_dispatches_the_chosen_scope_and_tracks_the_worker() {
    let mut state = State::default();
    state.connection = Connection::Online;
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.project_dir = Some("/work/raven".into());
    state.hub_items = vec![hub_item("sh-a", "My Skill!", false)];
    state.open_hub_install("sh-a", Some(HubScope::Project));
    state.set_hub_overwrite(true);
    state.set_hub_enable(false);
    state.install_hub_skill(false);
    let action = actions.try_recv().expect("the install is dispatched");
    let Action::HubInstall {
        id,
        scope,
        project_dir,
        overwrite,
        enable,
        ..
    } = action
    else {
        panic!("the action installs a hub skill");
    };
    assert_eq!(id, "sh-a");
    assert_eq!(scope, "project");
    assert_eq!(project_dir.as_deref(), Some("/work/raven"));
    assert!(overwrite);
    assert!(!enable);
    assert!(state.hub_install_busy);
    state.apply(
        Update::HubInstallFailed {
            item_id: "sh-a".into(),
            message: "disk full".into(),
            conflict: false,
        },
        &mut Tx::default(),
    );
    assert!(!state.hub_install_busy);
    assert_eq!(state.hub_install_id, "sh-a");
    assert_eq!(
        state.hub_install_err.as_deref(),
        Some(crate::i18n::shared_fill("gui.plug.op_failed", &[("err", "disk full")]).as_str())
    );
    state.close_hub_install();
    assert!(state.hub_install_err.is_none());
}

#[test]
fn installed_update_patches_the_row_and_clears_a_same_named_bundle() {
    let mut state = State::default();
    state.hub_items = vec![
        hub_item("sh-old", "shared", true),
        hub_item("sh-new", "shared", false),
    ];
    state.hub_items[0].installed_name = "shared".into();
    state.hub_install_id = "sh-new".into();
    state.hub_install_busy = true;
    state.apply(
        Update::HubInstalled {
            item_id: "sh-new".into(),
            item_skill_id: "sh-new".into(),
            result: HubInstallResult {
                name: "shared".into(),
                path: "~/.raven/workspace/skills/shared".into(),
                scope: "global".into(),
                size_bytes: 2048,
                ..Default::default()
            },
            block_name: "shared".into(),
            enable: true,
        },
        &mut Tx::default(),
    );
    assert!(!state.hub_install_busy);
    assert!(state.hub_install_id.is_empty());
    assert!(!state.hub_items[0].installed);
    assert!(state.hub_items[0].installed_name.is_empty());
    assert!(state.hub_items[1].installed);
    assert_eq!(state.hub_items[1].installed_name, "shared");
    assert!(
        state
            .ext_status
            .as_deref()
            .is_some_and(|status| status.contains("shared"))
    );
}

#[test]
fn remove_confirmation_names_both_copies_and_dispatches_them() {
    let mut state = State::default();
    state.connection = Connection::Online;
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.project_dir = Some("/work/raven".into());
    let item = hub_item("sh-a", "sql-style", true);
    let copies = HubCopies {
        global: true,
        project: true,
        project_name: "sql-style".into(),
        project_conflict: false,
    };
    state.ask_remove_hub_skill(&item, &copies);
    assert!(state.hub_remove_ask.is_some());
    state.cancel_remove_hub_skill();
    assert!(state.hub_remove_ask.is_none());
    state.ask_remove_hub_skill(&item, &copies);
    state.confirm_remove_hub_skill();
    let action = actions.try_recv().expect("the removal is dispatched");
    let Action::HubRemove {
        global_name,
        project_name,
        global,
        project,
        project_dir,
        ..
    } = action
    else {
        panic!("the action removes a hub skill");
    };
    assert_eq!(global_name, "sql-style");
    assert_eq!(project_name, "sql-style");
    assert!(global);
    assert!(project);
    assert_eq!(project_dir.as_deref(), Some("/work/raven"));
    assert!(state.hub_remove_busy);
}

#[test]
fn global_removal_waits_for_the_refreshed_shelf_before_announcing() {
    let mut state = State::default();
    state.skills_open = true;
    state.skills_tab = SkillsTab::Skills;
    state.skills_view = SkillsView::Hub;
    state.hub_loaded = true;
    state.hub_remove_busy = true;
    let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.apply(
        Update::HubRemoved {
            item_id: "sh-a".into(),
            item_name: "tool".into(),
            removed_global: true,
            removed_project: true,
            error: None,
        },
        &mut Tx::default(),
    );
    assert!(state.hub_remove_ask.is_none());
    assert!(!state.hub_loaded);
    assert!(state.pending_hub_removal.is_some());
    state.apply(
        Update::HubSearch {
            epoch: state.hub_epoch,
            more: false,
            page: 1,
            answer: Some(HubSearchResult {
                items: vec![hub_item("sh-a", "tool", false)],
                total: 1,
                ..Default::default()
            }),
            error: None,
        },
        &mut Tx::default(),
    );
    let status = state.ext_status.as_deref().unwrap_or("");
    assert!(
        status.contains("Global") && status.contains("Project"),
        "{status}"
    );
}

#[test]
fn removing_a_market_entry_that_survived_does_not_claim_it_was_removed() {
    let mut state = State::default();
    state.skills_open = true;
    state.skills_tab = SkillsTab::Skills;
    state.skills_view = SkillsView::Hub;
    state.hub_loaded = true;
    let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.apply(
        Update::HubRemoved {
            item_id: "sh-market".into(),
            item_name: "tool".into(),
            removed_global: true,
            removed_project: false,
            error: None,
        },
        &mut Tx::default(),
    );
    state.ext_status = None;
    state.apply(
        Update::HubSearch {
            epoch: state.hub_epoch,
            more: false,
            page: 1,
            answer: Some(HubSearchResult {
                items: vec![hub_item("sh-market", "tool", true)],
                total: 1,
                ..Default::default()
            }),
            error: None,
        },
        &mut Tx::default(),
    );
    assert!(state.ext_status.is_none());
}

#[test]
fn uninstalling_from_the_detail_uses_the_directory_name() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.skill_detail = Some(SkillDetail {
        info: crate::protocol::SkillDetailInfo {
            name: "sql-style".into(),
            path: "/skills/MySkill/SKILL.md".into(),
            ..Default::default()
        },
    });
    state.confirm_uninstall_skill();
    let action = actions.try_recv().expect("the removal is dispatched");
    let Action::UninstallSkill { name } = action else {
        panic!("the action uninstalls a skill");
    };
    assert_eq!(name, "MySkill");
}

#[test]
fn project_picker_ownership_switches_and_closes() {
    let mut state = State::default();
    state.toggle_picker(ProjectPickerOwner::All);
    assert_eq!(state.picker_owner, Some(ProjectPickerOwner::All));
    state.toggle_picker(ProjectPickerOwner::Install);
    assert_eq!(state.picker_owner, Some(ProjectPickerOwner::Install));
    assert!(state.project_menu_open);
    state.toggle_picker(ProjectPickerOwner::Install);
    assert!(!state.project_menu_open);
    assert!(state.picker_owner.is_none());
    state.project_show_drives = true;
    state.picker_back();
    assert!(!state.project_show_drives);
}

#[test]
fn an_unknown_project_list_action_hides_the_project_section() {
    let mut state = State::default();
    state.skill_filter = SkillFilter::Project;
    state.apply(
        Update::ProjectSkillsFailed("unknown skills action: project_list".into()),
        &mut Tx::default(),
    );
    assert!(state.project_unsupported);
    assert!(state.project_error.is_none());
    assert_eq!(state.skill_filter, SkillFilter::All);
}
