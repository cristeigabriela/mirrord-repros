//! Runs mirrord's own path conversion and pattern matching (copied unchanged from origin/main
//! 419d4b2e5) on the Azure workload identity token path, as the Windows open hook sees it.
//!
//! Copied files, unchanged (`git show origin/main:<path> > src/<file>`):
//! - `src/str_win.rs`: mirrord/str-win/src/lib.rs
//! - `src/pattern_path.rs`: mirrord/layer-lib/src/file/pattern_path.rs
//! - `src/unix_read_remote_by_default.rs`: mirrord/layer-lib/src/file/unix/read_remote_by_default.rs
//! - `src/windows_read_remote_by_default.rs`: mirrord/layer-lib/src/file/windows/read_remote_by_default.rs
//!
//! Copied into this file: see the comment above each item for its source.

#![allow(dead_code)]

mod pattern_path;
mod str_win;
mod unix_read_remote_by_default;
mod windows_read_remote_by_default;

use pattern_path::PatternPath;
use regex::{RegexSet, RegexSetBuilder};
use str_win::{GLOBAL_NAMESPACE_PATH, path_to_unix_path, string_to_u16_buffer, u16_buffer_to_string};
use winapi::um::fileapi::QueryDosDeviceW;

// ---- mirrord/layer-win/src/hooks/files/util.rs:153 (origin/main), unchanged ----

/// Check if NT path points to a harddisk.
///
/// # Arguments
///
/// * `path` - The path to check.
pub fn is_nt_path_disk_path<T: AsRef<str>>(path: T) -> bool {
    let mut path = path.as_ref();

    if !path.starts_with(GLOBAL_NAMESPACE_PATH) {
        return false;
    }

    // Remove global namespace path to normalize.
    path = &path[GLOBAL_NAMESPACE_PATH.len()..];

    // Make sure to support both \\??\\C: and \\??\\C:\abc
    let volume_path = path.split_once('\\').map(|(a, _)| a).unwrap_or(path);

    let mut path = [0u16; 512];
    let volume_path = string_to_u16_buffer(volume_path);

    let ret = unsafe {
        QueryDosDeviceW(
            volume_path.as_ptr() as _,
            path.as_mut_ptr() as _,
            path.len() as _,
        )
    };

    if ret == 0 {
        false
    } else {
        let path = u16_buffer_to_string(path).to_lowercase();

        // Multiple possible varaiations of this, but the start is always consistent.
        const DEVICE_HARDDISK: &str = "\\Device\\Harddisk";

        let prefix = DEVICE_HARDDISK.to_owned().to_lowercase();
        path.starts_with(&prefix)
    }
}

// ---- stand-ins for mirrord_config::feature::fs::FsModeConfig (only the variants check uses) ----

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FsModeConfig {
    Local,
    LocalWithOverrides,
    Read,
    Write,
}

// ---- mirrord/layer-lib/src/file/filter.rs:81 (origin/main), unchanged ----

#[derive(Debug, PartialEq)]
pub enum FileMode {
    /// `bool` is for whether the decision for this file mode to be local
    /// is from defaults.
    Local(bool),
    /// `bool` is for whether the decision for this file mode to be not found
    /// is from defaults.
    NotFound(bool),
    /// `bool` is for whether the decision for this file mode to be read only
    /// is from defaults.
    ReadOnly(bool),
    /// `bool` is for whether the decision for this file mode to be read write
    /// is from defaults.
    ReadWrite(bool),
}

// ---- mirrord/layer-lib/src/file/filter.rs:97 (origin/main), Windows fields only ----

#[derive(Debug)]
pub struct FileFilter {
    pub read_only: RegexSet,
    pub read_write: RegexSet,
    pub local: RegexSet,
    pub not_found: RegexSet,
    pub default_local: RegexSet,
    pub default_remote_ro: RegexSet,
    pub default_not_found: RegexSet,
    pub mode: FsModeConfig,
}

impl FileFilter {
    // filter.rs:114, with `Option<VecOrSingle<String>>` replaced by a slice.
    pub fn make_regex_set(patterns: &[&str]) -> Result<RegexSet, regex::Error> {
        RegexSetBuilder::new(patterns)
            .case_insensitive(true)
            .build()
    }

    // ---- filter.rs:175 (origin/main), body unchanged ----
    pub fn check<'p>(&self, path: impl Into<PatternPath<'p>>) -> Option<FileMode> {
        let path = path.into();

        match self.mode {
            FsModeConfig::Local => Some(FileMode::Local(false)),
            FsModeConfig::Read | FsModeConfig::Write | FsModeConfig::LocalWithOverrides => {
                if path.is_match(&self.not_found) {
                    Some(FileMode::NotFound(false))
                } else if path.is_match(&self.read_write) {
                    Some(FileMode::ReadWrite(false))
                } else if path.is_match(&self.read_only) {
                    Some(FileMode::ReadOnly(false))
                } else if path.is_match(&self.local) {
                    Some(FileMode::Local(false))
                } else if path.is_match(&self.default_not_found) {
                    Some(FileMode::NotFound(true))
                } else if path.is_match(&self.default_remote_ro) {
                    Some(FileMode::ReadOnly(true))
                } else if path.is_match(&self.default_local)
                    || self.mode == FsModeConfig::LocalWithOverrides
                {
                    Some(FileMode::Local(true))
                } else {
                    None
                }
            }
        }
    }
}

// ---- filter.rs:56 generate_remote_ro_set, parameterized on the list ----
fn remote_ro_set(patterns: &[&str]) -> RegexSet {
    RegexSetBuilder::new(patterns)
        .case_insensitive(true)
        .build()
        .expect("Building remote readonly path regex set failed")
}

// ---- layer-lib/src/file/windows/read_local_by_default.rs:13, static entries only (no %TEMP%) ----
fn windows_default_local() -> RegexSet {
    RegexSetBuilder::new([
        r".\.dll$",
        r".\.pdb$",
        r".\.so$",
        r".\.d$",
        r".\.pyc$",
        r".\.py$",
        r".\.jar$",
        r".\.class$",
        r".\.js$",
        r".\.pth$",
        r".\.plist$",
        r".\.nls$",
        r"venv\.cfg$",
        r"^(?i)^\/Users\/[^/]+\/AppData\/Local\/Programs\/Python",
        r"^(?i)^\/windows\/system32",
        r"^(?i)^\/Program Files",
    ])
    .case_insensitive(true)
    .build()
    .unwrap()
}

fn filter(read_only: &[&str], default_remote_ro: &[&str]) -> FileFilter {
    let empty = FileFilter::make_regex_set(&[]).unwrap();
    FileFilter {
        read_only: FileFilter::make_regex_set(read_only).unwrap(),
        read_write: empty.clone(),
        local: empty.clone(),
        not_found: empty.clone(),
        default_local: windows_default_local(),
        default_remote_ro: remote_ro_set(default_remote_ro),
        // Built from the home folder at runtime; no entry under /var.
        default_not_found: empty,
        mode: FsModeConfig::LocalWithOverrides,
    }
}

fn main() {
    let inputs = [
        // What NtCreateFile receives when Python opens "/var/run/secrets/..." with cwd on C:.
        r"\??\C:\var\run\secrets\azure\tokens\azure-identity-token",
        // Controls.
        r"\??\C:\Users\x\file",
        r"\??\D:\var\run\secrets\x",
        r"\\?\C:\var\run\secrets\x",
        r"C:\var\run\secrets\azure\tokens\azure-identity-token",
        "/var/run/secrets/azure/tokens/azure-identity-token",
    ];

    let user_pattern = r"^/var/run/secrets/.*";
    let unix_default = r"^/var/run/secrets(/|$)";
    let single = |p: &str| RegexSetBuilder::new([p]).case_insensitive(true).build().unwrap();

    let today = filter(&[], &windows_read_remote_by_default::PATHS);
    let workaround = filter(&[user_pattern], &windows_read_remote_by_default::PATHS);
    let with_unix_defaults = filter(&[], &unix_read_remote_by_default::PATHS);

    for input in inputs {
        println!("input: {input}");
        println!("  is_nt_path_disk_path: {}", is_nt_path_disk_path(input));
        let Some(unix) = path_to_unix_path(input) else {
            println!("  path_to_unix_path: None");
            continue;
        };
        let with_drive = unix.with_drive();
        let pp = PatternPath {
            path: &unix.path,
            with_drive: with_drive.as_deref(),
        };
        println!("  PatternPath.path       = {:?}", pp.path);
        println!("  PatternPath.with_drive = {:?}", pp.with_drive);
        println!("  {user_pattern:<24} is_match: {}", pp.is_match(&single(user_pattern)));
        println!("  {unix_default:<24} is_match: {}", pp.is_match(&single(unix_default)));
        println!("  check, localwithoverrides, Windows defaults (today): {:?}", today.check(pp));
        println!("  check, + read_only [{user_pattern}] (workaround): {:?}", workaround.check(pp));
        println!("  check, Unix default list as Windows default (fix): {:?}", with_unix_defaults.check(pp));
    }
}
