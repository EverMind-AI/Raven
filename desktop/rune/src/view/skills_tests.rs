//! Tests for skills behavior.

use super::{
    ExtSkill, TileTone, category_tone, hash_tone, mcp_chip, mcp_tone, pkg_chip, plugin_tone,
    skill_dir_path, skill_files, skill_install_line, skill_list_count, skill_matches,
    skill_tone, tool_tone,
};
use crate::protocol::{
    AgentPluginMcp, AgentPluginRow, McpServer, SkillDetailInfo, SkillInstall,
};

fn skill(name: &str, description: &str, source: &str, blocked: bool) -> ExtSkill {
    ExtSkill {
        name: name.into(),
        description: description.into(),
        source: source.into(),
        path: String::new(),
        always: false,
        hub: false,
        hub_id: String::new(),
        blocked,
    }
}

#[test]
fn a_skill_matches_by_name_or_description_ignoring_case() {
    let pdf = skill(
        "pdf-review",
        "Read a PDF and summarise what it says.",
        "workspace",
        false,
    );
    assert!(skill_matches("", &pdf));
    assert!(skill_matches("PDF", &pdf));
    assert!(skill_matches("summar", &pdf));
    assert!(!skill_matches("vision", &pdf));
}

#[test]
fn the_count_says_when_only_some_are_on() {
    let on = skill("a", "", "builtin", false);
    let off = skill("b", "", "builtin", true);
    assert_eq!(skill_list_count(&[&on, &off]), "1 of 2 on");
    assert_eq!(skill_list_count(&[&on]), "1");
}

#[test]
fn the_skill_directory_is_the_manifest_path_trimmed() {
    assert_eq!(
        skill_dir_path("/tmp/skills/pdf-review/SKILL.md"),
        "/tmp/skills/pdf-review"
    );
    assert_eq!(
        skill_dir_path("/tmp/skills/pdf-review/"),
        "/tmp/skills/pdf-review"
    );
    assert_eq!(skill_dir_path(""), "");
}

#[test]
fn a_skill_without_files_names_its_manifest() {
    assert_eq!(skill_files(&[]), vec!["SKILL.md".to_owned()]);
    let files = vec!["SKILL.md".to_owned(), "notes.md".to_owned()];
    assert_eq!(skill_files(&files), files);
}

#[test]
fn the_install_line_names_the_trigger_and_safety_score() {
    crate::i18n::set_language("en");
    let info = SkillDetailInfo {
        install: Some(SkillInstall {
            installed_at: None,
            version: "v1".into(),
            trigger: "use_skill".into(),
            score_safety: Some(0.9),
        }),
        ..SkillDetailInfo::default()
    };
    assert_eq!(
        skill_install_line(&info).as_deref(),
        Some("Installed in a session - Safety 0.9")
    );
}

#[test]
fn tile_tones_match_the_web_client_hash_and_tables() {
    assert_eq!(hash_tone(""), TileTone::Blue);
    assert_eq!(hash_tone("a"), TileTone::Amber);
    assert_eq!(hash_tone("ab"), TileTone::Plum);
    assert_eq!(skill_tone("a"), hash_tone("a"));
    assert_eq!(mcp_tone("docs"), hash_tone("mcp:docs"));
    assert_eq!(plugin_tone("pack"), hash_tone("pkg:pack"));
    assert_eq!(category_tone("DEV"), TileTone::Blue);
    assert_eq!(category_tone("SECURITY"), TileTone::Clay);
    assert_eq!(category_tone("FRONTEND-UI"), TileTone::Moss);
    assert_eq!(category_tone("PRODUCTIVITY"), TileTone::Amber);
    assert_eq!(category_tone("AI-ML"), TileTone::Plum);
    assert_eq!(category_tone("DATA"), TileTone::Teal);
    assert_eq!(category_tone("META"), TileTone::Slate);
    assert_eq!(category_tone("UNKNOWN"), TileTone::Slate);
    assert_eq!(tool_tone("web_search"), TileTone::Blue);
    assert_eq!(tool_tone("understand_media"), TileTone::Moss);
    assert_eq!(tool_tone("read_file"), TileTone::Slate);
}

fn mcp(name: &str) -> McpServer {
    McpServer {
        name: name.into(),
        transport: "sse".into(),
        state: "disconnected".into(),
        connected: false,
        tool_count: 0,
        error: None,
        enabled: true,
        auth_url: None,
        auth: Some("none".into()),
        credentialed: None,
    }
}

#[test]
fn mcp_chips_follow_enable_busy_credential_and_connection_state() {
    let mut server = mcp("docs");
    assert_eq!(mcp_chip(&server, false), "none");
    server.enabled = false;
    assert_eq!(mcp_chip(&server, true), "none");
    server.enabled = true;
    server.state = "connecting".into();
    assert_eq!(mcp_chip(&server, false), "connecting");
    server.state = "disconnected".into();
    assert_eq!(mcp_chip(&server, true), "connecting");
    server.auth = Some("oauth".into());
    server.credentialed = Some(false);
    assert_eq!(mcp_chip(&server, false), "setup");
    server.credentialed = Some(true);
    server.state = "connected".into();
    assert_eq!(mcp_chip(&server, false), "connected");
    server.state = "auth_required".into();
    assert_eq!(mcp_chip(&server, false), "failed");
    server.state = "error".into();
    assert_eq!(mcp_chip(&server, false), "failed");
}

fn package(name: &str) -> AgentPluginRow {
    AgentPluginRow {
        name: name.into(),
        version: "1.0".into(),
        description: String::new(),
        source: "/tmp/pkg".into(),
        notes: Vec::new(),
        skills: Vec::new(),
        skills_imported: false,
        problems: Vec::new(),
        mcp: AgentPluginMcp {
            servers: Vec::new(),
            allowed: false,
            live: false,
            problems: Vec::new(),
        },
    }
}

#[test]
fn package_chips_follow_restart_problem_and_import_state() {
    let mut pkg = package("acme");
    assert_eq!(pkg_chip(&pkg), "none");
    pkg.mcp.allowed = true;
    assert_eq!(pkg_chip(&pkg), "restart");
    pkg.mcp.live = true;
    pkg.problems.push("broken".into());
    assert_eq!(pkg_chip(&pkg), "problem");
    pkg.problems.clear();
    pkg.skills.push("docs".into());
    assert_eq!(pkg_chip(&pkg), "unimported");
    pkg.skills_imported = true;
    assert_eq!(pkg_chip(&pkg), "none");
}
