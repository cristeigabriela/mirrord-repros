//! Shows how `MiniDumpWriteDump` fails when the process handle lacks `PROCESS_VM_READ`, the way
//! mirrord's crash monitor calls it.
//!
//! The monitor creates the `.dmp` with `CREATE_ALWAYS`, then calls `MiniDumpWriteDump` with the
//! exception pointers that live in the crashed process (`ClientPointers: 1`). This program does the
//! same against a child of its own, with three handle rights, with and without exception info. It
//! also prints what `NtQueryObject` says each handle was actually granted.

use std::{
    io::{BufRead, BufReader},
    os::windows::process::CommandExt,
    process::{Command, Stdio},
    thread,
    time::Duration,
};

use windows_sys::{
    Wdk::Foundation::{NtQueryObject, ObjectBasicInformation},
    Win32::{
        Foundation::{CloseHandle, GetLastError, EXCEPTION_ACCESS_VIOLATION, GENERIC_WRITE, INVALID_HANDLE_VALUE},
        Storage::FileSystem::{CreateFileW, GetFileSize, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, FILE_SHARE_READ},
        System::{
            Diagnostics::Debug::{
                MiniDumpWithHandleData, MiniDumpWithIndirectlyReferencedMemory, MiniDumpWithProcessThreadData,
                MiniDumpWithThreadInfo, MiniDumpWithUnloadedModules, MiniDumpWriteDump, RtlCaptureContext, CONTEXT,
                EXCEPTION_POINTERS, EXCEPTION_RECORD, MINIDUMP_EXCEPTION_INFORMATION, MINIDUMP_TYPE,
            },
            Threading::{
                GetCurrentThreadId, OpenProcess, CREATE_NO_WINDOW, PROCESS_ACCESS_RIGHTS, PROCESS_QUERY_INFORMATION,
                PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, PROCESS_VM_READ,
            },
            WindowsProgramming::PUBLIC_OBJECT_BASIC_INFORMATION,
        },
    },
};

/// mirrord's default dump content (`DEFAULT_DUMP_TYPE` in `utils-win/src/diagnostics/dump.rs`).
const DUMP_TYPE: MINIDUMP_TYPE = MiniDumpWithThreadInfo
    | MiniDumpWithHandleData
    | MiniDumpWithUnloadedModules
    | MiniDumpWithIndirectlyReferencedMemory
    | MiniDumpWithProcessThreadData;

/// `RtlCaptureContext` saves with `fxsave`, which needs the 16-byte alignment `windows-sys` leaves
/// out of `CONTEXT`.
#[repr(C, align(16))]
struct AlignedContext(CONTEXT);

/// Whether the dump call gets the target's exception pointers, as the monitor's does after a crash.
#[derive(Clone, Copy)]
enum ExceptionInfo {
    Omitted,
    InTarget,
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(Some(0)).collect()
}

/// The child: builds a real `EXCEPTION_POINTERS` in its own memory, prints its thread id and that
/// address, then waits to be dumped. Nothing faults, so no crash handler or dialog runs.
fn target() {
    let context: &'static mut AlignedContext = Box::leak(Box::new(unsafe { std::mem::zeroed() }));
    // SAFETY: `context` is a writable, 16-byte-aligned CONTEXT.
    unsafe { RtlCaptureContext(&mut context.0) };
    let record: &'static mut EXCEPTION_RECORD = Box::leak(Box::new(unsafe { std::mem::zeroed() }));
    record.ExceptionCode = EXCEPTION_ACCESS_VIOLATION;
    let pointers: &'static mut EXCEPTION_POINTERS =
        Box::leak(Box::new(EXCEPTION_POINTERS { ExceptionRecord: record, ContextRecord: &mut context.0 }));
    // SAFETY: no preconditions.
    let thread_id = unsafe { GetCurrentThreadId() };
    println!("{thread_id} {}", pointers as *mut _ as usize);
    thread::sleep(Duration::from_secs(20));
}

/// Dumps `pid` through a handle opened with `access`, and prints what happened.
fn dump_once(pid: u32, access: PROCESS_ACCESS_RIGHTS, exception: &MINIDUMP_EXCEPTION_INFORMATION, info: ExceptionInfo, path: &str) {
    // SAFETY: plain call; the result is checked.
    let process = unsafe { OpenProcess(access, 0, pid) };
    if process.is_null() {
        println!("   OpenProcess failed: {}", std::io::Error::last_os_error());
        return;
    }

    // What the kernel actually granted; a security product can strip rights here without failing
    // the open.
    let mut basic: PUBLIC_OBJECT_BASIC_INFORMATION = unsafe { std::mem::zeroed() };
    // SAFETY: `basic` is writable for the size passed.
    let status = unsafe {
        NtQueryObject(
            process,
            ObjectBasicInformation,
            &mut basic as *mut _ as *mut _,
            std::mem::size_of::<PUBLIC_OBJECT_BASIC_INFORMATION>() as u32,
            std::ptr::null_mut(),
        )
    };
    println!("   NtQueryObject status {status:#x}, GrantedAccess {:#x}", basic.GrantedAccess);

    // The monitor's order: create the file first, then dump into it.
    // SAFETY: the path is null-terminated; the result is checked.
    let file = unsafe {
        CreateFileW(
            wide(path).as_ptr(),
            GENERIC_WRITE,
            FILE_SHARE_READ,
            std::ptr::null(),
            CREATE_ALWAYS,
            FILE_ATTRIBUTE_NORMAL,
            std::ptr::null_mut(),
        )
    };
    assert!(file != INVALID_HANDLE_VALUE, "the dump file must open");
    let exception = match info {
        ExceptionInfo::Omitted => std::ptr::null(),
        ExceptionInfo::InTarget => exception as *const _,
    };
    // SAFETY: valid handles; `exception` is null or points at a live struct.
    let ok = unsafe { MiniDumpWriteDump(process, pid, file, DUMP_TYPE, exception, std::ptr::null(), std::ptr::null()) };
    // MiniDumpWriteDump's last error is an HRESULT (Microsoft's docs), so print it in hex.
    // SAFETY: no preconditions.
    let error = unsafe { GetLastError() };
    // SAFETY: `file` is open.
    let size = unsafe { GetFileSize(file, std::ptr::null_mut()) };
    // SAFETY: both handles are open and owned here.
    unsafe {
        CloseHandle(file);
        CloseHandle(process);
    }
    if ok != 0 {
        println!("   MiniDumpWriteDump OK, file {size} bytes");
    } else {
        println!("   MiniDumpWriteDump FALSE, GetLastError {error:#010x}, file left at {size} bytes");
    }
}

fn main() {
    if std::env::args().nth(1).as_deref() == Some("target") {
        target();
        return;
    }

    let me = std::env::current_exe().expect("own path");
    let mut child = Command::new(&me)
        .arg("target")
        .stdout(Stdio::piped())
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
        .expect("start the target");
    let pid = child.id();
    let mut line = String::new();
    BufReader::new(child.stdout.take().expect("piped stdout"))
        .read_line(&mut line)
        .expect("the target prints its thread and pointer");
    let mut fields = line.split_whitespace();
    let thread_id: u32 = fields.next().and_then(|field| field.parse().ok()).expect("thread id");
    let pointers: usize = fields.next().and_then(|field| field.parse().ok()).expect("pointer address");
    println!("target pid {pid}, tid {thread_id}, EXCEPTION_POINTERS at {pointers:#x} (in the target)");

    // The pointers are the target's addresses, so dbghelp reads them through the process handle.
    let exception = MINIDUMP_EXCEPTION_INFORMATION {
        ThreadId: thread_id,
        ExceptionPointers: pointers as *mut EXCEPTION_POINTERS,
        ClientPointers: 1,
    };
    let rights: [(&str, PROCESS_ACCESS_RIGHTS); 3] = [
        ("QUERY_INFORMATION | VM_READ | SYNCHRONIZE (the monitor's)", PROCESS_QUERY_INFORMATION | PROCESS_VM_READ | PROCESS_SYNCHRONIZE),
        ("QUERY_INFORMATION | SYNCHRONIZE (VM_READ missing)", PROCESS_QUERY_INFORMATION | PROCESS_SYNCHRONIZE),
        ("QUERY_LIMITED_INFORMATION | SYNCHRONIZE", PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE),
    ];
    let out_dir = me.parent().expect("exe folder");
    for (info, info_label) in [(ExceptionInfo::Omitted, "no exception info"), (ExceptionInfo::InTarget, "with exception info")] {
        for (index, (label, access)) in rights.iter().enumerate() {
            println!("== {label}, {info_label}: requested {access:#x}");
            let path = out_dir.join(format!("dump-access-{info_label}-{index}.dmp").replace(' ', "-"));
            dump_once(pid, *access, &exception, info, &path.to_string_lossy());
        }
    }

    // Only the child this program started.
    child.kill().expect("end the target");
    let _ = child.wait();
}
