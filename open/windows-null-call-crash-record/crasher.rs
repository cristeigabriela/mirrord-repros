//! Tiny native crasher for the null-call dump repro.
//!
//! After about a second it faults in one of these ways:
//! - `worker-null`: a spawned worker thread calls a null function pointer (execute at 0).
//! - `worker-write`: a spawned worker thread writes to address 0 (valid instruction pointer).
//! - `main-null`: the main thread calls a null function pointer.
//!
//! It turns off the Windows Error Reporting dialog for itself first, so no "stopped working"
//! window can show up anywhere. That happens after mirrord's own filter has run.

use std::{env, process::ExitCode, thread, time::Duration};

const SEM_FAILCRITICALERRORS: u32 = 0x0001;
const SEM_NOGPFAULTERRORBOX: u32 = 0x0002;
const DELAY: Duration = Duration::from_secs(1);

#[link(name = "kernel32")]
unsafe extern "system" {
    fn SetErrorMode(mode: u32) -> u32;
}

#[inline(never)]
fn call_null() {
    let slot: usize = 0;
    // The volatile read hides the null from the optimizer, so the call really goes to 0.
    let address = unsafe { std::ptr::read_volatile(&slot) };
    let function: extern "system" fn() = unsafe { std::mem::transmute(address) };
    function();
}

#[inline(never)]
fn write_null() {
    let slot: usize = 0;
    let address = unsafe { std::ptr::read_volatile(&slot) } as *mut u32;
    unsafe { std::ptr::write_volatile(address, 0xDEAD) };
}

fn main() -> ExitCode {
    unsafe { SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX) };
    let mode = env::args().nth(1).unwrap_or_default();
    println!("crasher: pid={} mode={mode}", std::process::id());

    let fault: fn() = match mode.as_str() {
        "worker-null" | "main-null" => call_null,
        "worker-write" => write_null,
        _ => {
            eprintln!("crasher: unknown mode {mode:?}");
            return ExitCode::FAILURE;
        }
    };

    thread::sleep(DELAY);
    if mode == "main-null" {
        fault();
    } else {
        let worker = thread::Builder::new()
            .name("crasher-worker".into())
            .spawn(fault)
            .expect("spawn worker");
        let _ = worker.join();
    }
    println!("crasher: survived the fault");
    ExitCode::SUCCESS
}
