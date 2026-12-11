//! Prints what `std::env::temp_dir()` returns for TEMP/TMP folders of each length in a range, to
//! find where Windows stops using them.

use std::{path::PathBuf, process::Command};

fn main() {
    let mut args = std::env::args().skip(1);
    if args.next().as_deref() == Some("child") {
        println!("{}", std::env::temp_dir().display());
        return;
    }
    // Absolute, so that it has backslashes, as `temp_dir()` returns it.
    let base = std::path::absolute(PathBuf::from(std::env::args().nth(2).expect("base directory")))
        .expect("the base directory is made absolute");
    let me = std::env::current_exe().expect("own path");
    for length in 255..=264 {
        let padding = length - base.as_os_str().len() - 1;
        let temp = base.join("t".repeat(padding));
        std::fs::create_dir_all(&temp).expect("std creates the folder");
        assert_eq!(temp.as_os_str().len(), length);
        let output = Command::new(&me)
            .arg("child")
            .env("TEMP", &temp)
            .env("TMP", &temp)
            .output()
            .expect("child runs");
        let seen = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        let used = if seen.trim_end_matches('\\') == temp.to_string_lossy() {
            "used"
        } else {
            "ignored"
        };
        println!("TEMP of {length} characters: {used}; temp_dir() is {seen}");
    }
    std::fs::remove_dir_all(&base).ok();
}
