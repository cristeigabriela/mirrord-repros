# On Windows, a crash from calling a null function pointer leaves a crash record with no stack

**When a process under mirrord calls a null function pointer, mirrord's crash record lists 0 stack frames, though the minidump it writes alongside still names the caller.** A write to address 0 in the same program gets a 12-frame stack.

## What it shows

- **The walker gap is mirrord's.** A null call (execute at address 0) gives a record with an empty stack, on a worker thread and on the main thread, as a child and as a grandchild.
- **The same program's other crash gets a full stack.** A write to address 0 records 12 frames.
- **A null call doesn't break the dump.** Every case wrote a 211-237 KB minidump, and in the null-call dumps `.ecxr; k` names the caller, `crasher!crasher::call_null+0x2a`.
- **So a 0-byte dump next to a null-call record has another cause** than the crash itself.
- **One cause that fits:** a crash-monitor handle without `PROCESS_VM_READ` makes the monitor's dump call fail with `0x80070005` and leave a 0-byte file (`dump-access/`, no mirrord needed).

Terms:

- **layer:** the DLL mirrord injects into your app; it hooks file, network and process calls, and installs a crash handler.
- **crash record:** the small text file (`*.record.txt`) the layer's crash handler writes from inside the crashing process: code, address, faulting module and stack.
- **crash monitor:** a background `mirrord` process that watches every process in the session. On a crash it writes the minidump (`*.dmp`) from outside, with `MiniDumpWriteDump`, then the report and a session `.zip`.
- **walker:** the layer's stack walker, `walk` in `mirrord/utils-win/src/diagnostics/stack.rs`. It unwinds from the crash's register context.
- **null call:** calling a function pointer that holds 0. The CPU pushes the return address, then faults trying to execute address 0, so `Rip` is 0 and `[Rsp]` holds the caller's return address.

## Requirements

- Windows 10/11, x64.
- Rust, to build the crasher and `dump-access` (run with rustc 1.98.0; the crasher uses edition 2024).
- [uv](https://docs.astral.sh/uv/), for the runner. It brings Python 3.13 and `pywin32` 312 from the script's own header.
- The mirrord Windows binary below.
- Optional: `cdb` from the Debugging Tools for Windows, to read a dump.

## Run it

From this folder, in PowerShell:

```powershell
New-Item -ItemType Directory -Force runs | Out-Null
rustc -C opt-level=0 -g -C panic=abort --edition 2024 crasher.rs -o runs\crasher.exe
uv run run_null_call.py C:\path\to\mirrord.exe --shape child --shape grandchild
```

That runs three cases, each as a direct child of `mirrord exec` and as a grandchild started by Python:

| Case | What the crasher does, 1 s after start |
|---|---|
| `worker-null` | a new thread calls a null function pointer |
| `main-null` | the main thread calls a null function pointer |
| `worker-write` | a new thread writes to address 0 (control case: `Rip` stays valid) |

Each case gets a folder in `runs\` with the console output, layer log, crash record, minidump, report and session `.zip`. Nothing reaches a cluster: the runner sets mirrord's test-only proxy address to a port nothing listens on, and turns on the layer's trace-only mode.

**No windows open.** The runner starts mirrord on a fresh desktop that's never shown, inside a job object that ends every process it started when the run finishes. The crasher turns off the Windows Error Reporting dialog for itself. mirrord's crash dialog still opens, on that hidden desktop, and keeps the crash monitor alive about 15 s; the runner waits, lists what's left, then closes the job.

## Binary it was run against

| | |
|---|---|
| Version | mirrord 3.289.0, Windows x64 |
| SHA-256 | `99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3` |
| Download | `https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe` |

Check it before running: `(Get-FileHash .\mirrord.exe -Algorithm SHA256).Hash.ToLower()`.

The walker is the same on `main` at `419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f` (2026-12-10).

## Expected vs actual

**Expected:** a null call's record lists frame 0 as `0x0`, then the caller, then the rest of the thread, the way the dump does. **Actual (3.289.0):** the stack list is empty.

| Case | Record stack lines | Dump size | `.ecxr; k` in the dump |
|---|---|---|---|
| `worker-null`, child | **0** | 224,157 B | `0x0`, then `crasher!crasher::call_null+0x2a` |
| `worker-null`, grandchild | **0** | 235,914 B | not opened |
| `main-null`, child | **0** | 211,313 B | not opened |
| `main-null`, grandchild | **0** | 225,589 B | `0x0`, then `crasher!crasher::call_null+0x2a`, then `crasher!crasher::main+0x323` |
| `worker-write`, child | 12 | 230,790 B | not opened |
| `worker-write`, grandchild | 12 | 236,790 B | not opened |

Seen, 2026-12-10. An earlier run of the same cases the same day gave the same stack counts, with dumps of 214-243 KB.

### The null-call record (`worker-null`, child)

```text
mirrord layer crash
pid: 31180  tid: 13048
code: 0xc0000005 (access violation)
address: 0x0000000000000000
access: execute va=0x0000000000000000
faulting module: unknown
stack (bytes used by each frame, then address):
```

The console says the dump is fine:

```text
mirrord: crashed (0xc0000005) in unknown; crash record written next to the layer log
  2026-12-10T18:51:45.693387Z  INFO utils_win::diagnostics::monitor::server: crash monitor: wrote minidump, pid: 31180, path: <run folder>\mirrord-crash_20261210_155144_crasher_pid31180.dmp
```

### The write record (`worker-write`, child)

```text
mirrord layer crash
pid: 31840  tid: 10572
code: 0xc0000005 (access violation)
address: 0x00007ff7620a1378
access: write va=0x0000000000000000
faulting module: crasher.exe+0x1378
stack (bytes used by each frame, then address):
         80 0x00007ff7620a1378 crasher.exe+0x1378
         64 0x00007ff7620a3187 crasher.exe+0x3187
         64 0x00007ff7620a5d2b crasher.exe+0x5d2b
         64 0x00007ff7620a209e crasher.exe+0x209e
         96 0x00007ff7620a305a crasher.exe+0x305a
         96 0x00007ff7620a5be1 crasher.exe+0x5be1
         96 0x00007ff7620a2926 crasher.exe+0x2926
        336 0x00007ff7620a2e4c crasher.exe+0x2e4c
         64 0x00007ff7620a313e crasher.exe+0x313e
        176 0x00007ff7620aed93 crasher.exe+0xed93
         48 0x00007ff9dcebdda7 KERNEL32.DLL+0x2dda7
          0 0x00007ff9df2b9c6c ntdll.dll+0xc9c6c
```

### The dump names the caller (`worker-null`, child)

From this folder, with the crasher's PDB in `runs\`:

```powershell
cdb -z runs\<case folder>\<name>.dmp -y "srv*C:\symbols*https://msdl.microsoft.com/download/symbols;runs" -c ".lines -e; .ecxr; dqs @rsp L1; kn 5; q"
```

```text
rip=0000000000000000 rsp=000000eae5aff468 rbp=000000eae5aff860
000000ea`e5aff468  00007ff7`620a351a
 crasher!crasher::call_null+0x2a [...\windows-null-call-crash-record\crasher.rs @ 28]
 # Child-SP          RetAddr               Call Site
00 000000ea`e5aff468 00007ff7`620a351a     0x0
01 000000ea`e5aff470 00007ff7`620a5d2b     crasher!crasher::call_null+0x2a [...\windows-null-call-crash-record\crasher.rs @ 28]
02 000000ea`e5aff4b0 00007ff7`620a209e     crasher!core::ops::function::FnOnce::call_once<void (*)(),tuple$<> >+0xb [/rustc/88d9e12ae178fab0fb5cc050a94da85685d449ea/library\core\src\ops\function.rs @ 250]
03 000000ea`e5aff4f0 00007ff7`620a305a     crasher!std::sys::backtrace::__rust_begin_short_backtrace<void (*)(),tuple$<> >+0xe [/rustc/88d9e12ae178fab0fb5cc050a94da85685d449ea/library\std\src\sys\backtrace.rs @ 166]
04 000000ea`e5aff530 00007ff7`620a5be1     crasher!std::thread::lifecycle::spawn_unchecked::closure$1::closure$0<void (*)(),tuple$<> >+0x5a [/rustc/88d9e12ae178fab0fb5cc050a94da85685d449ea/library\std\src\thread\lifecycle.rs @ 70]
```

`[Rsp]` holds `crasher.exe+0x351a`, the instruction after `call rax` in `call_null` (`ub crasher+0x351a L2` shows `call rax` at `+0x28`). That's the ABI rule the fix uses.

The `main-null` grandchild dump is the same shape, on the main thread:

```text
00 000000c1`24cff9e8 00007ff7`620a351a     0x0
01 000000c1`24cff9f0 00007ff7`620a34b3     crasher!crasher::call_null+0x2a [...\windows-null-call-crash-record\crasher.rs @ 28]
02 000000c1`24cffa30 00007ff7`620a5d0b     crasher!crasher::main+0x323 [...\windows-null-call-crash-record\crasher.rs @ 62]
```

## Why the record is empty

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="null-call-stack-walk.dark.png">
  <img alt="A call to address 0 leaves the caller's return address at [Rsp]; today the walker stops at Rip 0 and records nothing; fixed, it records 0x0 and continues from [Rsp]" src="null-call-stack-walk.light.png">
</picture>

The walker's first check stops before it records anything:

```rust
if context.Rip == 0 || !in_stack {
    break;
}
```

[`stack.rs:124`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/utils-win/src/diagnostics/stack.rs#L124) (the same at tag `3.289.0`). Two lines later, a frame with no unwind data already takes its caller from `[Rsp]` ([`stack.rs:137-141`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/utils-win/src/diagnostics/stack.rs#L137-L141)). Address 0 is in no module, so it has no unwind data either. Letting the first frame through should recover the caller with the rule that's already there (read in source, not yet run).

## What a fixed build changes

**The record's stack starts with `0x0`, then the caller.** The record prints `module+offset`, not symbol names, so the caller shows as `crasher.exe+0x351a`; a debugger's `ln crasher+0x351a` names it `crasher!crasher::call_null+0x2a`. Expected first lines, derived from the dump's `Child-SP` column above (not run):

```text
stack (bytes used by each frame, then address):
          8 0x0000000000000000
         64 0x00007ff7620a351a crasher.exe+0x351a
         64 0x00007ff7620a5d2b crasher.exe+0x5d2b
         ...
```

From `crasher.exe+0x5d2b` down, it matches the write record's last 10 frames.

**The record shows registers.** At least `Rip`, `Rsp` and `[Rsp]`, so a walk that fails still leaves the caller's address in the file.

**A failed dump says why.** When `MiniDumpWriteDump` fails, the console line carries its error code and the access the monitor's process handle actually has, and no empty `.dmp` is left behind. On 3.289.0, a failure logs only `crash monitor: MiniDumpWriteDump failed, pid: <pid>` and leaves a 0-byte file. The `mirrord exec` runs above can't force that failure; `dump-access/` (next section) shows one way it happens.

To check a local build, point the runner at it:

```powershell
uv run run_null_call.py C:\path\to\your\build\mirrord.exe --shape child --shape grandchild
```

The `*-null-*` records should then list `0x0` and `crasher.exe+0x351a` first. The offset changes if you rebuild the crasher with another compiler; `ln` in the dump gives the right one.

## One way a dump comes out empty: no `PROCESS_VM_READ`

**Without `PROCESS_VM_READ` on the process handle, `MiniDumpWriteDump` with the crashed process's exception pointers fails with `0x80070005` (`E_ACCESSDENIED`) and leaves the file at 0 bytes.** That's the shape a 0-byte crash dump takes when something, such as a security product, strips that right from the crash monitor's handle. It doesn't prove that's what happened on any given machine; logging the error code and the granted access would.

`dump-access/` makes the monitor's call against a child of its own, which builds real exception pointers in its memory and never faults:

- the file is created first with `CREATE_ALWAYS`, then dumped into, as the monitor does;
- the dump type is mirrord's default, and the exception info has `ClientPointers: 1`, as the monitor passes it;
- each handle's real rights come from `NtQueryObject` (`GrantedAccess`).

```powershell
cd dump-access
cargo run -q
```

Output (seen, 2026-12-10, `windows-sys` 0.59, the version mirrord's `utils-win` uses):

```text
target pid 20672, tid 24192, EXCEPTION_POINTERS at 0x21add87fbe0 (in the target)
== QUERY_INFORMATION | VM_READ | SYNCHRONIZE (the monitor's), no exception info: requested 0x100410
   NtQueryObject status 0x0, GrantedAccess 0x101410
   MiniDumpWriteDump OK, file 125184 bytes
== QUERY_INFORMATION | SYNCHRONIZE (VM_READ missing), no exception info: requested 0x100400
   NtQueryObject status 0x0, GrantedAccess 0x101400
   MiniDumpWriteDump OK, file 10428 bytes
== QUERY_LIMITED_INFORMATION | SYNCHRONIZE, no exception info: requested 0x101000
   NtQueryObject status 0x0, GrantedAccess 0x101000
   MiniDumpWriteDump OK, file 10428 bytes
== QUERY_INFORMATION | VM_READ | SYNCHRONIZE (the monitor's), with exception info: requested 0x100410
   NtQueryObject status 0x0, GrantedAccess 0x101410
   MiniDumpWriteDump OK, file 126596 bytes
== QUERY_INFORMATION | SYNCHRONIZE (VM_READ missing), with exception info: requested 0x100400
   NtQueryObject status 0x0, GrantedAccess 0x101400
   MiniDumpWriteDump FALSE, GetLastError 0x80070005, file left at 0 bytes
== QUERY_LIMITED_INFORMATION | SYNCHRONIZE, with exception info: requested 0x101000
   NtQueryObject status 0x0, GrantedAccess 0x101000
   MiniDumpWriteDump FALSE, GetLastError 0x80070005, file left at 0 bytes
```

| Handle rights | Exception info | Result |
|---|---|---|
| with `VM_READ` (`0x10` set in `GrantedAccess`) | either | full dump, ~125 KB |
| without `VM_READ` | none | small dump, ~10 KB |
| without `VM_READ` | the target's, as the monitor passes it | **fails, `0x80070005`, 0-byte file** |

`GrantedAccess` also shows `0x1000` (`PROCESS_QUERY_LIMITED_INFORMATION`), which Windows adds to a `PROCESS_QUERY_INFORMATION` handle on its own. So a fixed monitor should test the `VM_READ` bit, not compare the whole mask.

The `.dmp` files land next to the built exe, in `target\debug\`.

## How it works

- **`crasher.rs`:** reads 0 through `read_volatile`, so the optimizer can't see the null, then calls it or writes through it. Built without optimization and with `panic=abort`, so frames stay plain.
- **`grandchild.py`:** starts the crasher from Python, so the crashing process is a grandchild of `mirrord exec`, as an app's helper processes are.
- **`run_null_call.py`:** runs `mirrord exec` per case on a hidden desktop in a kill-on-close job, with only the OS environment variables plus the mirrord settings it needs, and lists the files each case wrote.

## Cleanup

Delete `runs\` and `dump-access\target\`. Nothing else is written. The job object ends every process a case started, including the crash monitor, and `dump-access` ends its own child.

<details><summary>Dead end: "the dump fails because <code>Rip</code> is 0"</summary>

A 0-byte dump next to a null-call record suggested that `MiniDumpWriteDump` itself can't handle an exception context with `Rip == 0`. This repro rules that out: all four null-call cases wrote a full dump, and the console logged `crash monitor: wrote minidump` for each. A 0-byte dump needs another cause. A handle without `PROCESS_VM_READ` is one that gives exactly that shape (`dump-access/`, seen); whether it's the cause on a given machine needs the error code logged.

</details>
