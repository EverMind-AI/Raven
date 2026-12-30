//! Memory pane selection and availability.

use super::{MemoryHeroState, MemoryPane, memory_hero_state, memory_page_layout, memory_pane};
use crate::protocol::MemoryStats;

fn stats(
    backend: &str,
    available: &[&str],
    local_running: bool,
    cloud_key_set: bool,
) -> MemoryStats {
    MemoryStats {
        ok: true,
        backend: Some(backend.into()),
        episodes: 3,
        profiles: 1,
        agent_cases: 2,
        agent_skills: 4,
        note: None,
        available_backends: available.iter().map(|name| (*name).into()).collect(),
        local_running,
        local_startable: true,
        cloud_key_set,
        everme_status: None,
    }
}

#[test]
fn a_local_store_without_its_server_offers_to_start_it() {
    let down = stats("everos", &["everos", "everos-cloud"], false, false);
    assert_eq!(
        memory_pane(Some(&down), false, false, false, false),
        MemoryPane::LocalStart
    );
    let up = stats("everos", &["everos"], true, false);
    assert_eq!(
        memory_pane(Some(&up), false, false, false, false),
        MemoryPane::Store
    );
}

#[test]
fn a_cloud_store_without_a_key_asks_for_one() {
    let bare = stats("everos-cloud", &["everos", "everos-cloud"], false, false);
    assert_eq!(
        memory_pane(Some(&bare), false, false, false, false),
        MemoryPane::CloudKey
    );
    let keyed = stats("everos-cloud", &["everos", "everos-cloud"], false, true);
    assert_eq!(
        memory_pane(Some(&keyed), false, false, false, false),
        MemoryPane::Store
    );
    assert_eq!(
        memory_pane(Some(&keyed), true, false, false, false),
        MemoryPane::CloudKey
    );
    assert_eq!(
        memory_pane(Some(&keyed), false, true, false, false),
        MemoryPane::CloudKey
    );
}

#[test]
fn an_uninstalled_or_absent_store_leaves_the_list() {
    let missing = stats("everos-cloud", &["everos"], false, false);
    assert_eq!(
        memory_pane(Some(&missing), false, false, false, false),
        MemoryPane::Store
    );
    assert_eq!(
        memory_pane(None, false, false, false, false),
        MemoryPane::Store
    );
}

#[test]
fn an_everme_store_that_is_not_connected_asks_to_connect() {
    let mut down = stats("everme", &["everos", "everme"], false, false);
    down.everme_status = Some("unavailable".into());
    assert_eq!(
        memory_pane(Some(&down), false, false, false, false),
        MemoryPane::EverMeSetup
    );
    let mut ready = stats("everme", &["everos", "everme"], false, false);
    ready.everme_status = Some("ready".into());
    assert_eq!(
        memory_pane(Some(&ready), false, false, false, false),
        MemoryPane::Store
    );
}

#[test]
fn a_store_with_a_note_says_where_the_memories_live() {
    let mut noted = stats("everos", &["everos"], true, false);
    noted.note = Some("The memory plugin is not installed.".into());
    assert_eq!(
        memory_pane(Some(&noted), false, false, false, false),
        MemoryPane::Note
    );
}

#[test]
fn a_switch_in_flight_stands_over_the_panels_the_old_store_left() {
    let bare = stats("everos-cloud", &["everos", "everos-cloud"], false, false);
    assert_eq!(
        memory_pane(Some(&bare), false, false, true, false),
        MemoryPane::Switching
    );
    assert_eq!(
        memory_pane(None, false, false, true, false),
        MemoryPane::Switching
    );
}

#[test]
fn a_failed_read_takes_the_pane_when_no_panel_claims_it_first() {
    let up = stats("everos", &["everos"], true, false);
    assert_eq!(
        memory_pane(Some(&up), false, false, false, true),
        MemoryPane::Error
    );
    assert_eq!(
        memory_pane(None, false, false, false, true),
        MemoryPane::Error
    );
    let mut noted = stats("everos", &["everos"], true, false);
    noted.note = Some("The memory plugin is not installed.".into());
    assert_eq!(
        memory_pane(Some(&noted), false, false, false, true),
        MemoryPane::Note
    );
}

#[test]
fn the_hero_counts_answer_only_while_the_store_is_shown() {
    let up = stats("everos", &["everos"], true, false);
    assert_eq!(
        memory_hero_state(Some(&up), "episode", MemoryPane::Store),
        MemoryHeroState {
            counts: true,
            switchable: true,
            source: Some("Local EverOS"),
            shape: "helix",
        }
    );
    assert_eq!(
        memory_hero_state(Some(&up), "profile", MemoryPane::Store).shape,
        "bust"
    );
    assert_eq!(
        memory_hero_state(Some(&up), "agent_case", MemoryPane::Store).shape,
        "cube"
    );
    assert_eq!(
        memory_hero_state(Some(&up), "agent_skill", MemoryPane::Store).shape,
        "crystal"
    );
    let hidden = memory_hero_state(Some(&up), "episode", MemoryPane::LocalStart);
    assert_eq!(
        hidden,
        MemoryHeroState {
            counts: false,
            switchable: false,
            source: Some("Local EverOS"),
            shape: "nebula",
        }
    );
    let mut failed = stats("everos", &["everos"], true, false);
    failed.ok = false;
    let failed = memory_hero_state(Some(&failed), "episode", MemoryPane::Store);
    assert!(!failed.counts);
    assert!(failed.switchable);
    assert_eq!(failed.shape, "helix");
    let cloud = stats("everos-cloud", &["everos-cloud"], false, true);
    assert_eq!(
        memory_hero_state(Some(&cloud), "episode", MemoryPane::Store).source,
        Some("EverOS Cloud")
    );
    let mut odd = stats("mem0", &["mem0"], true, false);
    odd.backend = Some("mem0".into());
    assert_eq!(
        memory_hero_state(Some(&odd), "episode", MemoryPane::Store).source,
        None
    );
    assert_eq!(
        memory_hero_state(None, "episode", MemoryPane::Store).counts,
        false
    );
}

#[test]
fn a_small_page_compacts_its_hero_and_hides_the_figure() {
    let phone = memory_page_layout(390.0, 844.0);
    assert!(phone.compact && phone.phone && !phone.short);
    assert_eq!(phone.page_padding(), [24.0, 26.0, 22.0, 26.0]);
    assert_eq!(phone.hero_padding(), [24.0, 30.0, 20.0, 30.0]);
    assert_eq!(phone.hero_title_size(), 30.0);
    assert!(phone.hero_shows_sub());
    assert_eq!(phone.figure_size(358.0), (0.0, 0.0));

    let landscape = memory_page_layout(844.0, 390.0);
    assert!(landscape.compact && !landscape.phone && landscape.short);
    assert_eq!(landscape.hero_height(), 132.0);
    assert_eq!(landscape.hero_padding(), [13.0, 26.0, 11.0, 26.0]);
    assert_eq!(landscape.hero_title_size(), 22.0);
    assert!(!landscape.hero_shows_sub());
    assert_eq!(landscape.figure_size(812.0), (0.0, 0.0));

    let desktop = memory_page_layout(1060.0, 900.0);
    assert!(!desktop.compact && !desktop.phone && !desktop.short);
    assert_eq!(desktop.page_padding(), [24.0, 26.0, 22.0, 26.0]);
    assert_eq!(desktop.hero_height(), 228.0);
    assert_eq!(desktop.hero_title_size(), 30.0);
    assert!(desktop.hero_shows_sub());
    assert_eq!(desktop.figure_size(1004.0), (420.0, 228.0));

    let short_desktop = memory_page_layout(1060.0, 800.0);
    assert!(short_desktop.short);
    assert_eq!(short_desktop.hero_height(), 132.0);
    assert_eq!(short_desktop.hero_title_size(), 22.0);
    assert!(!short_desktop.hero_shows_sub());
    assert_eq!(short_desktop.figure_size(1004.0), (420.0, 132.0));
}
