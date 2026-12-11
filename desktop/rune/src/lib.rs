//! Shared Raven Rune application for the native window and the browser host.

#![deny(unsafe_code)]

pub mod app;
#[cfg(not(target_arch = "wasm32"))]
pub mod gateway;
#[cfg(target_os = "macos")]
#[allow(unsafe_code)]
pub mod macos;
#[cfg(not(target_arch = "wasm32"))]
pub mod native;
pub mod protocol;
pub mod view;

use rune::AppSpec;

use crate::app::State;

fn app_spec(init: fn() -> State) -> AppSpec<State> {
    AppSpec {
        min_size: Some((700.0, 510.0)),
        scenes: &[("demo", State::demo)],
        ..AppSpec::new("Raven Rune", (1060.0, 730.0), init, view::build)
    }
}

pub fn spec() -> AppSpec<State> {
    app_spec(State::default)
}

#[cfg(target_arch = "wasm32")]
fn demo_state() -> State {
    let mut state = State::default();
    state.demo();
    state
}

#[cfg(target_arch = "wasm32")]
#[wasm_bindgen::prelude::wasm_bindgen(start)]
pub fn start() {
    rune::run(app_spec(demo_state));
}
