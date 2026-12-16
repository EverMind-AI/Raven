//! Shared Raven Rune application for the native window and the browser host.

#![deny(unsafe_code)]

pub mod app;
#[cfg(not(target_arch = "wasm32"))]
pub mod gateway;
#[cfg(target_arch = "wasm32")]
pub mod gateway_web;
pub mod i18n;
#[cfg(not(target_arch = "wasm32"))]
pub mod launch;
#[cfg(target_os = "macos")]
#[allow(unsafe_code)]
pub mod macos;
#[cfg(not(target_arch = "wasm32"))]
pub mod native;
pub mod picker;
pub mod protocol;
pub mod rpc;
pub mod view;

use rune::AppSpec;

use crate::app::State;

fn poll(state: &mut State, seconds: f64, tx: &mut rune::Tx) -> bool {
    if state.poll_clock(seconds) {
        tx.wake_after_key(
            rune::WakeKey::new(1),
            std::time::Duration::from_millis(1000),
        );
        true
    } else {
        false
    }
}

fn app_spec(init: fn() -> State) -> AppSpec<State> {
    AppSpec {
        min_size: Some((700.0, 510.0)),
        scenes: &[("demo", State::demo)],
        poll: Some(poll),
        ..AppSpec::new("Raven Rune", (1060.0, 730.0), init, view::build)
    }
}

pub fn spec() -> AppSpec<State> {
    app_spec(State::default)
}

#[cfg(target_arch = "wasm32")]
#[wasm_bindgen::prelude::wasm_bindgen(start)]
pub fn start() {
    let app = rune::App::new(app_spec(State::default)).app_id("ai.evermind.raven.rune");
    let handle = app.handle();
    app.on_ready(move |_| {
        let worker = handle.clone();
        handle.update(move |state, _tx| {
            if state.commands.is_some() {
                return;
            }
            let (send, actions) = tokio::sync::mpsc::unbounded_channel();
            wasm_bindgen_futures::spawn_local(async move {
                let update = move |event| worker.update(move |state, tx| state.apply(event, tx));
                gateway_web::run(actions, update).await;
            });
            state.commands = Some(send);
        });
    })
    .run();
}
