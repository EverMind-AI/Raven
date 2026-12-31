//! Native window entry for the Raven Rune client.

use rune::App;
use tokio::sync::mpsc;

use crate::app::{Connection, Update};
use crate::gateway;

#[cfg(any(target_os = "macos", test))]
pub(crate) const MACOS_MENU_SHORTCUTS: [&str; 4] = ["mod+n", "mod+k", "mod+backslash", "mod+comma"];

#[cfg(any(target_os = "macos", test))]
fn macos_menu_items() -> [rune::MenuItem<crate::app::State>; 5] {
    let title = |key| crate::i18n::shared(key).expect("native menu title");
    let shortcut = |source: &str| {
        rune::Shortcut::parse_on(source, rune::KeyPlatform::Mac)
            .expect("a macOS menu shortcut parses")
    };
    [
        rune::MenuItem::new(
            title("gui.new_task"),
            crate::app::State::menu_new_conversation,
        )
        .id("file-new")
        .menu("File")
        .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[0]))
        .keys_first(),
        rune::MenuItem::separator().menu("File"),
        rune::MenuItem::new(title("gui.search"), crate::app::State::menu_search)
            .id("view-search")
            .menu("View")
            .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[1]))
            .keys_first(),
        rune::MenuItem::new(
            title("gui.set.kbd.rail"),
            crate::app::State::menu_toggle_rail,
        )
        .id("view-toggle-sidebar")
        .menu("View")
        .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[2]))
        .keys_first(),
        rune::MenuItem::new(
            title("gui.nav.set"),
            crate::app::State::menu_toggle_settings,
        )
        .id("app-settings")
        .menu("File")
        .key_equivalent(shortcut(MACOS_MENU_SHORTCUTS[3]))
        .keys_first(),
    ]
}

#[cfg(target_os = "macos")]
fn refresh_macos_menus(handle: &rune::AppHandle<crate::app::State>, language: &str) {
    crate::i18n::set_language(language);
    let _ = handle.set_menu(macos_menu_items());
}

pub fn run() {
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
        let _ = rune::set_app_icon(include_bytes!("../assets/raven.png").to_vec());
    }

    let app = App::new(crate::spec()).app_id(crate::app::PREFS_APP_ID);
    #[cfg(target_os = "macos")]
    let app = {
        rune::set_labels(|label| match label {
            rune::Label::Menu(name @ ("File" | "View")) => {
                Some(crate::i18n::localize(name.to_owned()))
            }
            _ => None,
        });
        app.standard_menus()
    };
    let handle = app.handle();
    app.on_ready(move |_| {
        let worker = handle.clone();
        handle.update(move |state, tx| {
            #[cfg(target_os = "macos")]
            refresh_macos_menus(&worker, &state.language);
            if state.connection == Connection::Demo || state.commands.is_some() {
                return;
            }
            let (send, actions) = mpsc::unbounded_channel();
            let task = std::thread::Builder::new()
                .name("raven-gateway".into())
                .spawn(move || {
                    let update = |event| {
                        #[cfg(target_os = "macos")]
                        let menus =
                            matches!(&event, Update::General { .. } | Update::LanguageSet { .. })
                                .then(|| worker.clone());
                        worker.update(move |state, tx| {
                            state.apply(event, tx);
                            #[cfg(target_os = "macos")]
                            if let Some(handle) = menus {
                                refresh_macos_menus(&handle, &state.language);
                            }
                        })
                    };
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
    fn the_macos_menu_uses_the_current_language() {
        crate::i18n::set_language("zh");
        let items = super::macos_menu_items();
        crate::i18n::set_language("en");
        for index in [0, 2, 3, 4] {
            assert!(!items[index].title().is_ascii());
        }
        assert_eq!(super::macos_menu_items()[0].title(), "New session");
    }

    #[test]
    fn the_macos_menu_shortcuts_parse() {
        for source in super::MACOS_MENU_SHORTCUTS {
            rune::Shortcut::parse_on(source, rune::KeyPlatform::Mac).expect(source);
        }
    }
}
