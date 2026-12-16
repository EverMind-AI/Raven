//! Locate the installed Raven CLI and prepare its launch on every desktop platform.
//!
//! The native window asks `raven web --print-url` for the one-time sign-in link.
//! The shell launcher macOS desktop apps use does the same job through POSIX
//! shell features that Windows does not have, so the native client plans the
//! launch in Rust and keeps the rules identical: the caller's PATH wins, the
//! conventional install directories are fallbacks, an unusable launch directory
//! moves to the instance scratch root, and a relative or tilde RAVEN_HOME is
//! resolved before that move.

use std::ffi::{OsStr, OsString};
use std::path::{Component, Path, PathBuf};

const CLI_NOT_FOUND: &str =
    "Could not start Raven. Check that the Raven CLI is installed and configured.";
const NO_WORKING_DIR: &str = "Could not determine the current working directory.";

pub struct LaunchPlan {
    pub program: PathBuf,
    pub cwd: Option<PathBuf>,
    pub raven_home: Option<PathBuf>,
    pub path: Option<OsString>,
}

struct PlanInputs<'a> {
    path: Option<&'a OsStr>,
    home: Option<&'a Path>,
    raven_home: Option<&'a OsStr>,
    cwd: &'a Path,
}

pub fn plan() -> Result<LaunchPlan, &'static str> {
    let cwd = std::env::current_dir().map_err(|_| NO_WORKING_DIR)?;
    let home = home_dir();
    let path = std::env::var_os("PATH");
    let raven_home = std::env::var_os("RAVEN_HOME");
    let fallback = fallback_dirs(home.as_deref());
    plan_from(
        PlanInputs {
            path: path.as_deref(),
            home: home.as_deref(),
            raven_home: raven_home.as_deref(),
            cwd: &cwd,
        },
        &fallback,
    )
}

fn plan_from(inputs: PlanInputs<'_>, fallback: &[PathBuf]) -> Result<LaunchPlan, &'static str> {
    let program = find_cli(inputs.path, inputs.cwd, fallback).ok_or(CLI_NOT_FOUND)?;
    let (effective_home, exported_home) =
        effective_raven_home(inputs.home, inputs.raven_home, inputs.cwd);
    let cwd = launch_directory(inputs.cwd, inputs.home, effective_home.as_deref());
    let path = extended_path(inputs.path, fallback);
    Ok(LaunchPlan {
        program,
        cwd,
        raven_home: exported_home,
        path,
    })
}

pub(crate) fn home_dir() -> Option<PathBuf> {
    #[cfg(windows)]
    {
        std::env::var_os("USERPROFILE")
            .or_else(|| std::env::var_os("HOME"))
            .map(PathBuf::from)
    }
    #[cfg(not(windows))]
    {
        std::env::var_os("HOME").map(PathBuf::from)
    }
}

fn cli_names() -> &'static [&'static str] {
    #[cfg(windows)]
    {
        &["raven.exe", "raven"]
    }
    #[cfg(not(windows))]
    {
        &["raven"]
    }
}

fn fallback_dirs(home: Option<&Path>) -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Some(home) = home {
        dirs.push(home.join(".local").join("bin"));
    }
    #[cfg(not(windows))]
    {
        for fixed in [
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ] {
            dirs.push(PathBuf::from(fixed));
        }
    }
    dirs
}

fn is_executable(path: &Path) -> bool {
    let Ok(metadata) = std::fs::metadata(path) else {
        return false;
    };
    if !metadata.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        metadata.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn find_cli(path_env: Option<&OsStr>, cwd: &Path, fallback: &[PathBuf]) -> Option<PathBuf> {
    let path_dirs: Vec<PathBuf> = path_env
        .map(std::env::split_paths)
        .into_iter()
        .flatten()
        .collect();
    for dir in path_dirs.iter().chain(fallback.iter()) {
        let base = if dir.as_os_str().is_empty() {
            cwd.to_path_buf()
        } else if dir.is_absolute() {
            dir.clone()
        } else {
            cwd.join(dir)
        };
        for name in cli_names() {
            let candidate = normalize_path(&base.join(name));
            if is_executable(&candidate) {
                return Some(candidate);
            }
        }
    }
    None
}

fn extended_path(path_env: Option<&OsStr>, fallback: &[PathBuf]) -> Option<OsString> {
    if fallback.is_empty() {
        return path_env.map(OsStr::to_os_string);
    }
    let mut dirs: Vec<PathBuf> = path_env
        .map(std::env::split_paths)
        .into_iter()
        .flatten()
        .collect();
    dirs.extend(fallback.iter().cloned());
    std::env::join_paths(dirs)
        .ok()
        .or_else(|| path_env.map(OsStr::to_os_string))
}

fn non_whitespace(value: &OsStr) -> bool {
    value.to_string_lossy().trim().chars().next().is_some()
}

fn expand_tilde(raw: &OsStr, home: Option<&Path>) -> PathBuf {
    let Some(home) = home else {
        return PathBuf::from(raw);
    };
    let Some(text) = raw.to_str() else {
        return PathBuf::from(raw);
    };
    if text == "~" {
        return home.to_path_buf();
    }
    if let Some(rest) = text.strip_prefix("~/").or_else(|| text.strip_prefix("~\\")) {
        return home.join(rest);
    }
    PathBuf::from(raw)
}

fn absolute_against(path: &Path, cwd: &Path) -> PathBuf {
    let joined = if path.is_absolute() {
        path.to_path_buf()
    } else {
        cwd.join(path)
    };
    normalize_path(&joined)
}

fn normalize_path(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                if !out.pop() && !out.has_root() {
                    out.push(component.as_os_str());
                }
            }
            _ => out.push(component.as_os_str()),
        }
    }
    out
}

fn physical(path: &Path) -> PathBuf {
    match std::fs::canonicalize(path) {
        Ok(resolved) => strip_verbatim_prefix(resolved),
        Err(_) => normalize_path(path),
    }
}

#[cfg(windows)]
fn strip_verbatim_prefix(path: PathBuf) -> PathBuf {
    let Some(text) = path.to_str() else {
        return path;
    };
    if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
        return PathBuf::from(format!(r"\\{rest}"));
    }
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        return PathBuf::from(rest);
    }
    path
}

#[cfg(not(windows))]
fn strip_verbatim_prefix(path: PathBuf) -> PathBuf {
    path
}

fn same_path(left: &Path, right: &Path) -> bool {
    let left = physical(left);
    let right = physical(right);
    #[cfg(windows)]
    {
        left.to_string_lossy()
            .eq_ignore_ascii_case(&right.to_string_lossy())
    }
    #[cfg(not(windows))]
    {
        left == right
    }
}

fn effective_raven_home(
    home: Option<&Path>,
    raven_home_env: Option<&OsStr>,
    cwd: &Path,
) -> (Option<PathBuf>, Option<PathBuf>) {
    let explicit = raven_home_env
        .filter(|value| non_whitespace(value))
        .map(|value| absolute_against(&expand_tilde(value, home), cwd));
    if let Some(explicit) = explicit {
        return (Some(explicit.clone()), Some(explicit));
    }
    let default = home.map(|home| absolute_against(&home.join(".raven"), cwd));
    (default, None)
}

fn launch_directory(cwd: &Path, home: Option<&Path>, raven_home: Option<&Path>) -> Option<PathBuf> {
    let at_root = cwd.parent().is_none();
    let unusable = at_root
        || home.is_some_and(|home| same_path(cwd, home))
        || raven_home.is_some_and(|raven_home| {
            same_path(cwd, raven_home) || same_path(cwd, &raven_home.join("workspace"))
        });
    if !unusable {
        return None;
    }
    let scratch = raven_home
        .map(|raven_home| normalize_path(&raven_home.join("tmp")))
        .or_else(|| home.map(|home| normalize_path(&home.join(".raven").join("tmp"))));
    if let Some(scratch) = scratch
        && std::fs::create_dir_all(&scratch).is_ok()
    {
        return Some(scratch);
    }
    Some(std::env::temp_dir())
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::sync::atomic::{AtomicU32, Ordering};

    use super::*;

    static NEXT_TEMP: AtomicU32 = AtomicU32::new(0);

    struct TempDir {
        path: PathBuf,
    }

    impl TempDir {
        fn new() -> Self {
            let serial = NEXT_TEMP.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir()
                .join(format!("raven-rune-launch-{}-{serial}", std::process::id()));
            let _ = fs::remove_dir_all(&path);
            fs::create_dir_all(&path).expect("temp dir");
            Self { path }
        }

        fn path(&self) -> &Path {
            &self.path
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.path);
        }
    }

    fn write_cli(dir: &Path, name: &str) {
        fs::create_dir_all(dir).expect("cli dir");
        let path = dir.join(name);
        fs::write(&path, b"#!/bin/sh\nexit 0\n").expect("write cli");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mut permissions = fs::metadata(&path).expect("metadata").permissions();
            permissions.set_mode(0o755);
            fs::set_permissions(&path, permissions).expect("chmod");
        }
    }

    fn joined_path(dirs: &[&Path]) -> OsString {
        std::env::join_paths(dirs.iter().map(|dir| dir.to_path_buf())).expect("join path")
    }

    #[test]
    fn caller_path_wins_and_is_made_absolute_before_any_cwd_move() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        let chosen_dir = temp.path().join("caller-bin");
        let fallback_dir = home.join(".local").join("bin");
        write_cli(&chosen_dir, "raven");
        write_cli(&fallback_dir, "raven");
        let project = temp.path().join("project");
        fs::create_dir_all(&project).expect("project");
        let path = joined_path(&[&chosen_dir]);

        let plan = plan_from(
            PlanInputs {
                path: Some(&path),
                home: Some(&home),
                raven_home: None,
                cwd: &project,
            },
            &[fallback_dir],
        )
        .expect("plan");

        assert_eq!(plan.program, chosen_dir.join("raven"));
        assert_eq!(plan.cwd, None);
        assert_eq!(plan.raven_home, None);
        let entries: Vec<PathBuf> = std::env::split_paths(&plan.path.expect("path")).collect();
        assert_eq!(entries[0], chosen_dir);
        assert!(entries.contains(&home.join(".local").join("bin")));
    }

    #[test]
    fn falls_back_to_the_conventional_install_directory() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        let fallback_dir = home.join(".local").join("bin");
        write_cli(&fallback_dir, "raven");
        let project = temp.path().join("project");
        fs::create_dir_all(&project).expect("project");
        let path = joined_path(&[&temp.path().join("empty-bin")]);

        let plan = plan_from(
            PlanInputs {
                path: Some(&path),
                home: Some(&home),
                raven_home: None,
                cwd: &project,
            },
            std::slice::from_ref(&fallback_dir),
        )
        .expect("plan");

        assert_eq!(plan.program, fallback_dir.join("raven"));
    }

    #[test]
    fn relative_path_entries_resolve_against_the_original_cwd() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        let project = temp.path().join("project");
        fs::create_dir_all(&project).expect("project");
        write_cli(&project.join("bin"), "raven");
        let path = OsString::from("bin");

        let plan = plan_from(
            PlanInputs {
                path: Some(&path),
                home: Some(&home),
                raven_home: None,
                cwd: &project,
            },
            &[],
        )
        .expect("plan");

        assert_eq!(plan.program, project.join("bin").join("raven"));
    }

    #[test]
    fn unusable_launch_directories_move_to_the_scratch_root() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        let default_raven_home = home.join(".raven");
        write_cli(&home.join(".local").join("bin"), "raven");
        let project = temp.path().join("project");
        fs::create_dir_all(&project).expect("project");
        let scratch = default_raven_home.join("tmp");

        for cwd in [
            PathBuf::from("/"),
            home.clone(),
            default_raven_home.clone(),
            default_raven_home.join("workspace"),
        ] {
            let plan = plan_from(
                PlanInputs {
                    path: None,
                    home: Some(&home),
                    raven_home: None,
                    cwd: &cwd,
                },
                &[home.join(".local").join("bin")],
            )
            .expect("plan");
            assert_eq!(plan.cwd.as_deref(), Some(scratch.as_path()), "cwd {cwd:?}");
        }

        let plan = plan_from(
            PlanInputs {
                path: None,
                home: Some(&home),
                raven_home: None,
                cwd: &project,
            },
            &[home.join(".local").join("bin")],
        )
        .expect("plan");
        assert_eq!(plan.cwd, None);
    }

    #[test]
    fn relative_and_tilde_raven_home_resolve_before_the_cwd_move() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        write_cli(&home.join(".local").join("bin"), "raven");
        let fallback = [home.join(".local").join("bin")];

        let relative = OsString::from("custom-home");
        let plan = plan_from(
            PlanInputs {
                path: None,
                home: Some(&home),
                raven_home: Some(&relative),
                cwd: &home,
            },
            &fallback,
        )
        .expect("plan");
        let custom = home.join("custom-home");
        assert_eq!(plan.raven_home.as_deref(), Some(custom.as_path()));
        assert_eq!(plan.cwd.as_deref(), Some(custom.join("tmp").as_path()));

        let tilde = OsString::from("~/custom-home");
        let plan = plan_from(
            PlanInputs {
                path: None,
                home: Some(&home),
                raven_home: Some(&tilde),
                cwd: &home,
            },
            &fallback,
        )
        .expect("plan");
        assert_eq!(plan.raven_home.as_deref(), Some(custom.as_path()));
    }

    #[test]
    fn whitespace_raven_home_is_treated_as_unset() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        write_cli(&home.join(".local").join("bin"), "raven");
        let whitespace = OsString::from("   ");
        let plan = plan_from(
            PlanInputs {
                path: None,
                home: Some(&home),
                raven_home: Some(&whitespace),
                cwd: &home,
            },
            &[home.join(".local").join("bin")],
        )
        .expect("plan");

        assert_eq!(plan.raven_home, None);
        assert_eq!(
            plan.cwd.as_deref(),
            Some(home.join(".raven").join("tmp").as_path())
        );
    }

    #[test]
    fn a_missing_cli_is_reported_without_a_plan() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        let project = temp.path().join("project");
        fs::create_dir_all(&project).expect("project");

        let error = plan_from(
            PlanInputs {
                path: None,
                home: Some(&home),
                raven_home: None,
                cwd: &project,
            },
            &[],
        )
        .err();

        assert_eq!(error, Some(CLI_NOT_FOUND));
    }

    #[cfg(unix)]
    #[test]
    fn non_executable_files_are_not_the_cli() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        let bin = temp.path().join("bin");
        fs::create_dir_all(&bin).expect("bin");
        fs::write(bin.join("raven"), b"not executable").expect("write");
        let path = joined_path(&[&bin]);

        let error = plan_from(
            PlanInputs {
                path: Some(&path),
                home: Some(&home),
                raven_home: None,
                cwd: temp.path(),
            },
            &[],
        )
        .err();

        assert_eq!(error, Some(CLI_NOT_FOUND));
    }

    #[cfg(unix)]
    #[test]
    fn a_symlinked_home_is_resolved_for_the_launch_directory_check() {
        let temp = TempDir::new();
        let real = temp.path().join("real-home");
        fs::create_dir_all(&real).expect("real");
        write_cli(&real.join(".local").join("bin"), "raven");
        let link = temp.path().join("home-link");
        std::os::unix::fs::symlink(&real, &link).expect("symlink");

        let plan = plan_from(
            PlanInputs {
                path: None,
                home: Some(&link),
                raven_home: None,
                cwd: &link,
            },
            &[real.join(".local").join("bin")],
        )
        .expect("plan");

        assert_eq!(
            plan.cwd.as_deref(),
            Some(link.join(".raven").join("tmp").as_path())
        );
    }

    #[cfg(windows)]
    #[test]
    fn windows_looks_for_raven_exe_in_the_fallback_directory() {
        let temp = TempDir::new();
        let home = temp.path().join("home");
        let fallback_dir = home.join(".local").join("bin");
        write_cli(&fallback_dir, "raven.exe");

        let plan = plan_from(
            PlanInputs {
                path: None,
                home: Some(&home),
                raven_home: None,
                cwd: temp.path(),
            },
            std::slice::from_ref(&fallback_dir),
        )
        .expect("plan");

        assert_eq!(plan.program, fallback_dir.join("raven.exe"));
    }
}
