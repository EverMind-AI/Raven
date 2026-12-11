//! Binary entry point for the native window; the browser host starts from `lib.rs`.

fn main() {
    #[cfg(not(target_arch = "wasm32"))]
    raven_rune::native::run();
}
