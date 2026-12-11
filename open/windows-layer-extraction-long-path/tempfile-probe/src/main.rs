//! Replays the calls `write_layer` makes, one by one, in a directory past MAX_PATH, to see which
//! one fails. Then tries the same with a verbatim (`\\?\`) directory.

use std::{
    ffi::OsString,
    os::windows::ffi::OsStrExt,
    path::{Path, PathBuf},
};

use windows_sys::Win32::Storage::FileSystem::{FILE_ATTRIBUTE_NORMAL, MoveFileExW, SetFileAttributesW};

fn wide(path: &Path) -> Vec<u16> {
    path.as_os_str().encode_wide().chain(Some(0)).collect()
}

fn report<T: std::fmt::Debug>(step: &str, result: std::io::Result<T>) -> Option<T> {
    match result {
        Ok(value) => {
            println!("  ok   {step}: {value:?}");
            Some(value)
        }
        Err(error) => {
            println!("  FAIL {step}: {error} (kind {:?})", error.kind());
            None
        }
    }
}

fn win32(step: &str, ok: i32) {
    if ok == 0 {
        println!("  FAIL {step}: {}", std::io::Error::last_os_error());
    } else {
        println!("  ok   {step}");
    }
}

fn main() {
    let base = PathBuf::from(std::env::args().nth(1).expect("base directory argument"));
    let mut dir = base.clone();
    while dir.as_os_str().len() < 262 {
        dir.push("long-path-segment-0123456789");
    }
    std::fs::create_dir_all(&dir).expect("std creates long directories");
    println!("directory ({} chars): {}", dir.as_os_str().len(), dir.display());

    println!("raw tempfile steps:");
    let file = report("NamedTempFile::new_in", tempfile::NamedTempFile::new_in(&dir)).unwrap();
    println!("  temp path is {} chars", file.path().as_os_str().len());
    report("std::fs::write(temp)", std::fs::write(file.path(), b"layer"));
    let target = dir.join("layer.dll");
    let (temp_w, target_w) = (wide(file.path()), wide(&target));
    // SAFETY: both buffers are NUL-terminated UTF-16 that outlive the calls.
    win32("SetFileAttributesW(temp, NORMAL)", unsafe {
        SetFileAttributesW(temp_w.as_ptr(), FILE_ATTRIBUTE_NORMAL)
    });
    // SAFETY: as above.
    win32("MoveFileExW(temp, target, 0)", unsafe {
        MoveFileExW(temp_w.as_ptr(), target_w.as_ptr(), 0)
    });
    drop(file);

    println!("tempfile persist_noclobber, raw directory:");
    let file = tempfile::NamedTempFile::new_in(&dir).unwrap();
    report(
        "persist_noclobber",
        file.persist_noclobber(&target).map(|_| ()).map_err(|e| e.error),
    );
    println!("  target exists after: {}", target.exists());

    println!("verbatim directory:");
    let absolute = report("std::path::absolute", std::path::absolute(&dir)).unwrap();
    let mut verbatim = OsString::from(r"\\?\");
    verbatim.push(absolute.as_os_str());
    let verbatim = PathBuf::from(verbatim);
    let vtarget = verbatim.join("layer.dll");
    let file = tempfile::NamedTempFile::new_in(&verbatim).unwrap();
    std::fs::write(file.path(), b"layer").unwrap();
    report(
        "persist_noclobber (first)",
        file.persist_noclobber(&vtarget).map(|_| ()).map_err(|e| e.error),
    );
    let file = tempfile::NamedTempFile::new_in(&verbatim).unwrap();
    report(
        "persist_noclobber (second, target exists)",
        file.persist_noclobber(&vtarget).map(|_| ()).map_err(|e| e.error),
    );
    println!("  raw target exists: {}, reads {:?}", target.exists(), std::fs::read(&target).ok());
    println!(
        "  directory entries: {:?}",
        std::fs::read_dir(&dir).unwrap().map(|e| e.unwrap().file_name()).collect::<Vec<_>>()
    );

    println!("canonicalize for comparison:");
    report("std::fs::canonicalize", std::fs::canonicalize(&dir));

    std::fs::remove_dir_all(&base).ok();
}
