//! Native window entry for the Raven Rune client.

use rune::App;
use tokio::sync::mpsc;

use crate::app::{Connection, Update};
use crate::gateway;

#[cfg(any(target_os = "macos", test))]
pub(crate) const MACOS_MENU_SHORTCUTS: [&str; 4] = ["mod+n", "mod+k", "mod+backslash", "mod+comma"];

#[cfg(any(target_os = "macos", test))]
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
fn macos_menus(app: App<crate::app::State>) -> App<crate::app::State> {
    let shortcut = |source: &str| {
        rune::Shortcut::parse_on(source, rune::KeyPlatform::Mac)
            .expect("a macOS menu shortcut parses")
    };
    app.standard_menus()
        .menu_item(
            rune::MenuItem::new("New Conversation", crate::app::State::menu_new_conversation)
                .id("file-new")
                .menu("File")
                .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[0]))
                .keys_first(),
        )
        .menu_item(rune::MenuItem::separator().menu("File"))
        .menu_item(
            rune::MenuItem::new("Search...", crate::app::State::menu_search)
                .id("view-search")
                .menu("View")
                .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[1]))
                .keys_first(),
        )
        .menu_item(
            rune::MenuItem::new("Toggle Sidebar", crate::app::State::menu_toggle_rail)
                .id("view-toggle-sidebar")
                .menu("View")
                .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[2]))
                .keys_first(),
        )
        .menu_item(
            rune::MenuItem::new("Settings...", crate::app::State::menu_toggle_settings)
                .id("app-settings")
                .menu("File")
                .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[3]))
                .keys_first(),
        )
}

pub fn run() {
    #[cfg(target_os = "macos")]
    {
        let mut args = std::env::args()
            .skip(1)
            .filter(|arg| !arg.starts_with("-psn_"));
        match args.next().as_deref() {
            Some("--web-host-self-test") => std::process::exit(crate::macos::selftest()),
            _ if std::env::var("RAVEN_RUNE_WEB_HOST").as_deref() == Ok("1") => {
                crate::macos::run();
                return;
            }
            _ => {}
        }
    }

    #[cfg(any(
        target_os = "windows",
        all(
            unix,
            not(target_os = "macos"),
            not(target_os = "ios"),
            not(target_os = "android")
        )
    ))]
    {
        let _ = rune::set_app_icon(include_bytes!("../../../ui-web/src/assets/raven.png").to_vec());
    }

    let app = App::new(crate::spec()).app_id(crate::app::PREFS_APP_ID);
    #[cfg(target_os = "macos")]
    let app = macos_menus(app);
    let handle = app.handle();
    app.on_ready(move |_| {
        let worker = handle.clone();
        handle.update(move |state, tx| {
            if state.connection == Connection::Demo || state.commands.is_some() {
                return;
            }
            let (send, actions) = mpsc::unbounded_channel();
            let task = std::thread::Builder::new()
                .name("raven-gateway".into())
                .spawn(move || {
                    let update = |event| worker.update(move |state, tx| state.apply(event, tx));
                    match tokio::runtime::Builder::new_current_thread()
                        .enable_all()
                        .build()
                    {
                        Ok(runtime) => runtime.block_on(gateway::run(actions, update)),
                        Err(_) => update(Update::Offline(
                            "Could not initialize the gateway worker.".into(),
                        )),
                    }
                });
            if task.is_ok() {
                state.commands = Some(send);
            } else {
                state.apply(
                    Update::Offline("Could not start the gateway worker.".into()),
                    tx,
                );
            }
        });
    })
    .run();
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_macos_menu_shortcuts_parse() {
        for source in super::MACOS_MENU_SHORTCUTS {
            rune::Shortcut::parse_on(source, rune::KeyPlatform::Mac).expect(source);
        }
    }
}
