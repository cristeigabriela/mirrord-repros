//! Shows that a DLL's `CompanyName` can be read from its NT device path, in another process.
//!
//! The plan this checks: a process lists its own modules, turns each into the NT path of the
//! mapped file with `GetMappedFileNameW` (`\Device\HarddiskVolumeN\...`), and hands the paths to a
//! helper process. The helper reads each file's version resource through `\\?\GLOBALROOT` plus that
//! path. So the version APIs never run inside the first process.
//!
//! Run with no arguments, or with a third-party DLL's path as the only argument. The `read` mode
//! is the "helper": the program starts itself with `read <path>` to read a path in a new process.

use std::{
    ffi::OsStr,
    fmt, io,
    os::windows::ffi::OsStrExt,
    process::{Command, ExitCode},
    ptr,
};

use winapi::{
    shared::minwindef::{DWORD, HMODULE, LPVOID, UINT},
    um::{
        errhandlingapi::GetLastError,
        libloaderapi::{
            GetModuleFileNameW, GetModuleHandleW, LoadLibraryExW, LOAD_LIBRARY_AS_DATAFILE,
            LOAD_LIBRARY_AS_IMAGE_RESOURCE,
        },
        processthreadsapi::GetCurrentProcess,
        psapi::GetMappedFileNameW,
        winver::{GetFileVersionInfoSizeW, GetFileVersionInfoW, VerQueryValueW},
    },
};

/// Long enough for any NT path; `GetMappedFileNameW` truncates rather than failing on a short one.
const PATH_BUFFER_LEN: usize = 32_768;

/// Why a `CompanyName` could not be read.
enum VersionError {
    /// `GetFileVersionInfoSizeW` returned 0; carries `GetLastError`.
    Size(io::Error),
    /// `GetFileVersionInfoW` returned `FALSE`; carries `GetLastError`.
    Data(io::Error),
    /// The block has no `\VarFileInfo\Translation` value.
    NoTranslation,
    /// The first translation has no `CompanyName` string.
    NoCompany,
}

impl fmt::Display for VersionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Size(error) => write!(f, "GetFileVersionInfoSizeW returned 0: {error}"),
            Self::Data(error) => write!(f, "GetFileVersionInfoW returned FALSE: {error}"),
            Self::NoTranslation => write!(f, "no \\VarFileInfo\\Translation value"),
            Self::NoCompany => write!(f, "no CompanyName string"),
        }
    }
}

fn wide(text: &str) -> Vec<u16> {
    OsStr::new(text).encode_wide().chain(Some(0)).collect()
}

fn last_error() -> io::Error {
    // SAFETY: reads this thread's last-error value; no preconditions.
    io::Error::from_raw_os_error(unsafe { GetLastError() } as i32)
}

/// The DOS path the loader reports for a module, e.g. `C:\Windows\System32\KERNEL32.DLL`.
fn dos_path(module: HMODULE) -> String {
    let mut buffer = vec![0u16; PATH_BUFFER_LEN];
    // SAFETY: the buffer is writable for the length passed.
    let len = unsafe { GetModuleFileNameW(module, buffer.as_mut_ptr(), buffer.len() as DWORD) };
    String::from_utf16_lossy(&buffer[..len as usize])
}

/// The NT device path of the file mapped at `address` in this process.
fn mapped_nt_path(address: LPVOID) -> io::Result<String> {
    let mut buffer = vec![0u16; PATH_BUFFER_LEN];
    // SAFETY: the buffer is writable for the length passed; `address` is inside a mapping.
    let len = unsafe {
        GetMappedFileNameW(GetCurrentProcess(), address, buffer.as_mut_ptr(), buffer.len() as DWORD)
    };
    if len == 0 {
        return Err(last_error());
    }
    Ok(String::from_utf16_lossy(&buffer[..len as usize]))
}

/// Reads `CompanyName` the way mirrord's `utils-win` `module_company` does: size, data, first
/// translation, then that translation's `CompanyName`.
fn company_name(path: &str) -> Result<String, VersionError> {
    let path = wide(path);
    let mut ignored: DWORD = 0;
    // SAFETY: `path` is null-terminated.
    let size = unsafe { GetFileVersionInfoSizeW(path.as_ptr(), &mut ignored) };
    if size == 0 {
        return Err(VersionError::Size(last_error()));
    }

    let mut block = vec![0u8; size as usize];
    // SAFETY: `block` is writable for `size` bytes.
    let ok = unsafe { GetFileVersionInfoW(path.as_ptr(), 0, size, block.as_mut_ptr() as LPVOID) };
    if ok == 0 {
        return Err(VersionError::Data(last_error()));
    }

    // The value is an array of [language, codepage] u16 pairs, `len` in bytes; take the first.
    let (translation, bytes) = query(&block, "\\VarFileInfo\\Translation").ok_or(VersionError::NoTranslation)?;
    if bytes < 4 {
        return Err(VersionError::NoTranslation);
    }
    // SAFETY: `translation` points at at least two u16s inside `block`, checked just above.
    let (language, codepage) = unsafe {
        let pair = translation as *const u16;
        (*pair, *pair.add(1))
    };

    // A string value's `len` counts characters, including the terminating null.
    let key = format!("\\StringFileInfo\\{language:04x}{codepage:04x}\\CompanyName");
    let (company, chars) = query(&block, &key).ok_or(VersionError::NoCompany)?;
    // SAFETY: `company` points at `chars` u16s inside `block`, per `VerQueryValueW`.
    let company = unsafe { std::slice::from_raw_parts(company as *const u16, chars as usize) };
    Ok(String::from_utf16_lossy(company).trim_end_matches('\0').to_owned())
}

/// One value from a version block: a pointer into `block`, and its length as `VerQueryValueW`
/// reports it.
fn query(block: &[u8], key: &str) -> Option<(LPVOID, UINT)> {
    let key = wide(key);
    let mut value: LPVOID = ptr::null_mut();
    let mut len: UINT = 0;
    // SAFETY: `block` came from `GetFileVersionInfoW`, and `key` is null-terminated.
    let ok = unsafe { VerQueryValueW(block.as_ptr() as LPVOID, key.as_ptr(), &mut value, &mut len) };
    if ok == 0 || value.is_null() || len == 0 {
        return None;
    }
    Some((value, len))
}

fn show(label: &str, path: &str) {
    println!("== {label}");
    println!("   path: {path}");
    match company_name(path) {
        Ok(company) => println!("   CompanyName: {company:?}"),
        Err(error) => println!("   failed: {error}"),
    }
}

/// Reads `path` in a fresh process, the way the planned helper would.
fn show_in_helper(label: &str, path: &str) {
    let me = std::env::current_exe().expect("own path");
    let output = Command::new(me).args(["read", path]).output().expect("start helper");
    let helper = String::from_utf8_lossy(&output.stdout);
    println!("== {label} (read by helper process)");
    for line in helper.lines().skip(1) {
        println!("{line}");
    }
}

/// Shows one module: its DOS path, its NT path with `\\?\GLOBALROOT` here and in a helper.
fn show_module(name: &str, dos: &str, base: LPVOID) -> Option<String> {
    show(&format!("{name}: DOS path"), dos);
    let nt = match mapped_nt_path(base) {
        Ok(nt) => nt,
        Err(error) => {
            println!("== {name}: GetMappedFileNameW failed: {error}");
            return None;
        }
    };
    // The prefix routes a Win32 path into the NT object namespace, where `\Device\...` lives.
    let globalroot = format!("\\\\?\\GLOBALROOT{nt}");
    show(&format!("{name}: \\\\?\\GLOBALROOT + mapped NT path"), &globalroot);
    show_in_helper(&format!("{name}: \\\\?\\GLOBALROOT + mapped NT path"), &globalroot);
    Some(nt)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let [mode, path] = &args[..] {
        if mode == "read" {
            show("helper", path);
            return ExitCode::SUCCESS;
        }
    }

    // SAFETY: kernel32 is loaded in every Win32 process.
    let kernel32 = unsafe { GetModuleHandleW(wide("kernel32.dll").as_ptr()) };
    let Some(kernel32_nt) = show_module("kernel32", &dos_path(kernel32), kernel32 as LPVOID) else {
        return ExitCode::FAILURE;
    };

    match args.first() {
        Some(third_party) => {
            // Mapped as an image, like a loaded DLL, but none of its code runs.
            let flags = LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE;
            // SAFETY: the path is null-terminated; the flags keep its code from running.
            let module = unsafe { LoadLibraryExW(wide(third_party).as_ptr(), ptr::null_mut(), flags) };
            if module.is_null() {
                println!("== third-party: LoadLibraryExW failed: {}", last_error());
            } else {
                // A data-file or resource module's handle has its low bits set; the base is below.
                let base = (module as usize & !3) as LPVOID;
                // The loader keeps no file name for such a module, so the argument is its DOS path.
                show_module("third-party", third_party, base);
            }
        }
        None => println!("== third-party: skipped, no DLL path given"),
    }

    // A 32-bit DLL on the same volume, read from this 64-bit process. The volume prefix comes from
    // kernel32's NT path, since that's the system volume's device name.
    let volume_end = kernel32_nt.to_ascii_lowercase().find("\\windows\\").expect("system volume");
    let volume = &kernel32_nt[..volume_end];
    show(
        "SysWOW64 kernel32: \\\\?\\GLOBALROOT + NT path",
        &format!("\\\\?\\GLOBALROOT{volume}\\Windows\\SysWOW64\\kernel32.dll"),
    );

    // Without the prefix, the Win32 layer treats `\Device\...` as a path on the current drive.
    show("kernel32: bare NT path, no prefix", &kernel32_nt);
    ExitCode::SUCCESS
}
