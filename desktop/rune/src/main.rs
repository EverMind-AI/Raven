//! Native Raven session client built on Rune.

#![forbid(unsafe_code)]

mod app;
mod gateway;
mod protocol;
mod view;

use rune::{App, AppSpec};
use tokio::sync::mpsc;

use app::{Connection, State};
use gateway::Update;

fn main() {
    let spec = AppSpec {
        min_size: Some((700.0, 510.0)),
        scenes: &[("demo", State::demo)],
        ..AppSpec::new("Raven Rune", (1060.0, 730.0), State::default, view::build)
    };
    let app = App::new(spec).app_id("ai.evermind.raven.rune");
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
