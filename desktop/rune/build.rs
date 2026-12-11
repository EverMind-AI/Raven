//! Builds the shared Raven WebKit host for the macOS Rune executable.

use std::env;
use std::path::PathBuf;
use std::process::Command;

fn main() {
    let source = "../macos/RavenDesktop.swift";
    println!("cargo:rerun-if-changed={source}");
    println!("cargo:rerun-if-env-changed=DEVELOPER_DIR");
    println!("cargo:rerun-if-env-changed=SDKROOT");
    println!("cargo:rerun-if-env-changed=MACOSX_DEPLOYMENT_TARGET");
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("macos") {
        return;
    }

    let arch = match env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
        Ok("aarch64") => "arm64",
        Ok("x86_64") => "x86_64",
        _ => panic!("Unsupported macOS architecture"),
    };
    let minimum = env::var("MACOSX_DEPLOYMENT_TARGET").unwrap_or_else(|_| "12.0".into());
    let target = format!("{arch}-apple-macosx{minimum}");
    let directory = PathBuf::from(env::var_os("OUT_DIR").expect("Cargo supplies OUT_DIR"));
    let filename = "libRavenRuneWebHost.dylib";
    let library = directory.join(filename);

    let status = Command::new("/usr/bin/xcrun")
        .args([
            "--sdk",
            "macosx",
            "swiftc",
            "-parse-as-library",
            "-emit-library",
        ])
        .args([
            "-module-name",
            "RavenRuneWebHost",
            "-D",
            "RAVEN_RUNE_EMBEDDED",
        ])
        .args([
            "-target",
            &target,
            "-framework",
            "Cocoa",
            "-framework",
            "WebKit",
        ])
        .args([
            "-Xlinker",
            "-install_name",
            "-Xlinker",
            &format!("@rpath/{filename}"),
        ])
        .arg(source)
        .arg("-o")
        .arg(&library)
        .status()
        .expect("Install Xcode Command Line Tools to build the Raven Rune WebKit host");
    assert!(
        status.success(),
        "The Raven Rune WebKit host failed to compile"
    );

    println!("cargo:rustc-link-search=native={}", directory.display());
    println!("cargo:rustc-link-lib=dylib=RavenRuneWebHost");
    println!("cargo:rustc-link-arg-bin=raven-rune=-Wl,-rpath,@executable_path/../Frameworks");
    println!(
        "cargo:rustc-link-arg-bin=raven-rune=-Wl,-rpath,{}",
        directory.display()
    );
}
