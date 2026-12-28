//! Rune window host for the existing Raven Desktop WebKit controller.

use std::ffi::{CString, c_char, c_void};
use std::ptr::NonNull;

use rune::raw_window_handle::{HasWindowHandle, RawWindowHandle};
use rune::{App, AppSpec, Cx, El, NativeView, Titlebar, el, text};

unsafe extern "C" {
    fn raven_rune_web_host_attach(parent: *mut c_void, launcher_path: *const c_char)
    -> *mut c_void;
    fn raven_rune_web_host_detach(host: *mut c_void);
    fn raven_rune_web_host_selftest() -> i32;
}

struct WebHost {
    controller: NonNull<c_void>,
    _slot: NativeView,
}

impl WebHost {
    fn attach(slot: &NativeView) -> Option<Self> {
        let handle = slot.window_handle().ok()?;
        let RawWindowHandle::AppKit(handle) = handle.as_raw() else {
            return None;
        };
        let launcher = CString::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../macos/scripts/launch.sh",
        ))
        .ok()?;

        // Rune posts on_ready on the UI thread once the slot is mounted.
        let controller =
            unsafe { raven_rune_web_host_attach(handle.ns_view.as_ptr(), launcher.as_ptr()) };
        Some(Self {
            controller: NonNull::new(controller)?,
            _slot: slot.clone(),
        })
    }
}

impl Drop for WebHost {
    fn drop(&mut self) {
        // The controller's retain is consumed on the same UI thread that attached it.
        unsafe { raven_rune_web_host_detach(self.controller.as_ptr()) };
    }
}

struct State {
    slot: NativeView,
    host: Option<WebHost>,
    failed: bool,
}

impl State {
    fn new() -> Self {
        Self {
            slot: NativeView::new(),
            host: None,
            failed: false,
        }
    }
}

fn view(state: &State, cx: &mut Cx<State>) -> El {
    let theme = rune::tok::theme(cx.system_dark());
    let page = el().w_full().h_full().fill(theme.bg);
    if state.failed {
        page.center().child(
            text("Could not attach the Raven WebKit view. Relaunch Raven Rune.").color(theme.text),
        )
    } else {
        page.native_view(&state.slot)
    }
}

pub fn selftest() -> i32 {
    // The policy self-test starts on the main thread and does not create a window.
    unsafe { raven_rune_web_host_selftest() }
}

pub fn run() {
    let spec = AppSpec {
        min_size: Some((880.0, 560.0)),
        ..AppSpec::new("Raven Rune", (1280.0, 860.0), State::new, view)
    };
    let app = App::new(spec)
        .app_id("ai.evermind.raven.rune")
        .standard_menus()
        .titlebar(Titlebar::new(38.0));
    let handle = app.handle();
    app.on_ready(move |_| {
        handle.update(|state, _| {
            if state.host.is_none() {
                state.host = WebHost::attach(&state.slot);
                state.failed = state.host.is_none();
            }
        });
    })
    .run();
}
