# With `MIRRORD_LOG` set, a piped Windows child stalls 30 s at startup

**With `MIRRORD_LOG=mirrord=trace`, every PowerShell that a Python parent starts with `stderr=PIPE` takes 30 s to start under mirrord on Windows; without it, about 30 ms.** The layer writes its trace to the child's stderr pipe from inside `DllMain`, while the parent is still inside `CreateProcess` and can't read that pipe yet.

## What it shows

- **The stall:** each `subprocess.Popen()` takes ~30,020 ms with `MIRRORD_LOG=mirrord=trace`, and ~30 ms without it. The child then runs normally.
- **Where it blocks:** the child's load thread sits in `WriteFile` on its own stderr handle, inside the layer's `DllMain`. The parent sits in mirrord's `CreateProcess` hook, waiting for that load to finish. A debugger shows both (below).
- **What else breaks:** the child's stderr carries mirrord's text, ~112 KB with trace and one ~230-byte line without it. A parent that compares or parses stderr sees bytes the program never wrote. mirrord also files a "layer failed to initialize" crash report for every stalled child, although each one came up and exited 0.
- **Not only trace:** `mirrord=info` stalled too. A value with no `mirrord` target didn't, but it left every layer log file empty (see "Other `MIRRORD_LOG` values").
- **Since when:** 3.271.0 stalls like 3.289.0. 3.270.0 can't serve as a "before" run (see "Dead ends").

Terms:

- **layer**: the DLL mirrord injects into your app; it hooks file, network and process calls.
- **`DllMain`**: the function Windows calls when a DLL loads, under the loader lock. Since 3.271.0 the layer sets itself up there, logging included.
- **`CreateProcess` hook**: when a hooked app starts a child, mirrord creates it suspended, loads the layer into it with a remote `LoadLibraryW` thread, and waits for that thread. Only then does the app's `CreateProcess` call return.
- **inject wait**: that wait, 30 s at most (`DEFAULT_REMOTE_WAIT` in mirrord's injector). After it, mirrord gives up waiting and lets `CreateProcess` return.
- **trace-only mode**: a test mode in which the layer installs its hooks and log sinks as usual but never connects to a cluster.

## Requirements

- Windows 10 or 11, x64, with Windows PowerShell 5.1 (built in).
- [uv](https://docs.astral.sh/uv/) (run with 0.12.7). It fetches Python 3.11 and `pywin32` for the script.
- `mirrord.exe` for Windows: a release, or a local build. No cluster, no Kubernetes config.

## Run it

From this folder, in PowerShell. Download the release and check its SHA-256 first:

```powershell
New-Item -ItemType Directory -Force bin\3.289.0 | Out-Null
Invoke-WebRequest https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe -OutFile bin\3.289.0\mirrord.exe
(Get-FileHash bin\3.289.0\mirrord.exe -Algorithm SHA256).Hash.ToLower()
# expect 99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3
```

Then run the two default cases (`MIRRORD_LOG=mirrord=trace`, then unset):

```powershell
uv run --script run.py bin\3.289.0\mirrord.exe
```

Other options:

```powershell
# Other MIRRORD_LOG values ('none' leaves it unset), more runs, output elsewhere
uv run --script run.py <path\to\mirrord.exe> --log mirrord=debug --log none --runs 5 --output-dir <folder>

# Also the checks a fixed build adds: two sessions sharing one log folder, and a child killed
# before its layer is ready (see "What a fixed build changes")
uv run --script run.py <path\to\mirrord.exe> --shared-folder --kill-before-ready
```

- **Time:** a case with the stall takes ~30 s per run, so ~2 min for the defaults. A case without it takes seconds.
- **Exit code:** 0 when every case passes every check in "What a fixed build changes", 1 otherwise. A release exits 1.
- **Output:** one folder per case under `cases\` (ignored by git): `console.txt` (the root's output), `child-N.stdout.bin` and `child-N.stderr.bin`, mirrord's layer logs and crash reports. It holds your local paths, so don't publish it whole.

### Why it runs this way

| Choice | Why |
|---|---|
| An inactive desktop (`CreateDesktop`, `STARTUPINFO.lpDesktop`) | Nothing it starts can show a window on your screen or take focus, PowerShell's console host included. |
| A kill-on-close job object, assigned before the process resumes | Every process in the tree, mirrord's own helpers too, ends when the script ends, even if a run hangs. |
| Trace-only mode, `MIRRORD_TEST_INTPROXY_ADDR=127.0.0.1:1`, `operator: false`, `telemetry: false` | No cluster and no network. `MIRRORD_TEST_INTPROXY_ADDR` makes `mirrord exec` skip starting an agent and internal proxy. The injection path, the `CreateProcess` hook and the log sinks run as usual. |
| A minimal environment, with `TEMP` and `MIRRORD_LAYER_LOG_PATH` set to the case folder | Your shell's settings, tokens and proxies don't leak in, and everything mirrord writes stays in one folder. |
| The root's stdout and stderr go to a file | A file never fills, so only the PowerShell children's pipes can stall. |
| One run without mirrord first | It records the bytes PowerShell really writes (`ok\r\n` on stdout, nothing on stderr), to compare against. |

## Binary it was run against

| Version | SHA-256 (checked locally) | Download |
|---|---|---|
| 3.289.0 | `99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3` | `https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe` |
| 3.271.0 | `06190b9764ebf302facaef925bd247230aabb9383da3adab5f40d6864878ac71` | `https://github.com/metalbear-co/mirrord/releases/download/3.271.0/mirrord.exe` |
| 3.270.0 | `e9ca972b4767e30899683b349f0e9d1a5f0ab58821ce44e81f51809d873e31c5` | `https://github.com/metalbear-co/mirrord/releases/download/3.270.0/mirrord.exe` |

Each hash also matches the digest GitHub lists for the release asset.

## Expected vs actual

| Case | Expected (correct behavior) | Actual, 3.289.0 (seen, 2026-12-10) |
|---|---|---|
| `MIRRORD_LOG=mirrord=trace` | `Popen()` returns in well under 1 s | **~30,025 ms** every run |
| `MIRRORD_LOG=mirrord=trace` | child stderr empty, as without mirrord | **111,916-114,198 B** of layer trace |
| `MIRRORD_LOG` unset | child stderr empty | **226 B**: the layer's "initializing file logger" line |
| either | no crash report for a child that started and exited 0 | trace: one "layer failed to initialize" report per child |

### This script, against 3.289.0 (seen, 2026-12-10)

Paths scrubbed to `<output>`.

```text
mirrord 3.289.0, sha256 99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3; parent Python 3.11.9
no mirrord: output in <output>\no-mirrord-tqavmy8r
  parent: run=1 pid=12508 popen_ms=2 total_ms=245 rc=0 stdout='ok' stderr_bytes=0
3.289.0 MIRRORD_LOG=mirrord=trace: output in <output>\3.289.0-log-mirrord_trace-lvfgd0aw
  still running 15 s after the root exited, ended by the job: conhost.exe(13840), mirrord.exe(30604)
  parent: run=1 pid=17844 popen_ms=30024 total_ms=30321 rc=0 stdout='ok' stderr_bytes=111916
  parent: run=2 pid=22920 popen_ms=30029 total_ms=30231 rc=0 stdout='ok' stderr_bytes=114198
  parent: run=3 pid=1428 popen_ms=30026 total_ms=30313 rc=0 stdout='ok' stderr_bytes=112746
  layer log mirrord-layer_20261210_155308_powershell_pid17844: layer configuration -> DetourGuard initialized: 30.00 s
  layer log mirrord-layer_20261210_155339_powershell_pid22920: layer configuration -> DetourGuard initialized: 29.98 s
  layer log mirrord-layer_20261210_155409_powershell_pid1428: layer configuration -> DetourGuard initialized: 29.99 s
  verdict: 3.289.0 MIRRORD_LOG=mirrord=trace: stall: yes, Popen max 30029 ms, stderr max 114198 B, mirrord exit=0
  checks: no stall: FAIL; app output identical to no mirrord (0/3): FAIL; pre-ready event in own log file (3/3): pass
3.289.0 MIRRORD_LOG=unset: output in <output>\3.289.0-log-unset-qjukapqc
  parent: run=1 pid=32388 popen_ms=193 total_ms=451 rc=0 stdout='ok' stderr_bytes=226
  parent: run=2 pid=24264 popen_ms=26 total_ms=243 rc=0 stdout='ok' stderr_bytes=226
  parent: run=3 pid=16948 popen_ms=36 total_ms=250 rc=0 stdout='ok' stderr_bytes=226
  layer log mirrord-layer_20261210_155504_powershell_pid16948: layer configuration -> DetourGuard initialized: markers not both logged
  layer log mirrord-layer_20261210_155504_powershell_pid24264: layer configuration -> DetourGuard initialized: markers not both logged
  layer log mirrord-layer_20261210_155504_powershell_pid32388: layer configuration -> DetourGuard initialized: markers not both logged
  verdict: 3.289.0 MIRRORD_LOG=unset: stall: no, Popen max 193 ms, stderr max 226 B, mirrord exit=0
  checks: no stall: pass; app output identical to no mirrord (0/3): FAIL; pre-ready event in own log file (3/3): pass
summary: 0/2 cases pass every check
```

- **`layer configuration -> DetourGuard initialized`** is the gap between two consecutive layer log lines in the child. With trace, it's the whole 30 s.
- **"markers not both logged"** is expected without `MIRRORD_LOG`: `layer configuration` is a trace-level line, so the file doesn't get it at the default level.
- **"still running … ended by the job"** names a second `mirrord.exe` (the crash monitor, which outlives the CLI when it has reports to bundle) and a console host. The job ends them. It isn't part of this bug.

### Other `MIRRORD_LOG` values (seen, 3.289.0, 2026-12-10)

Is there a `MIRRORD_LOG` value that's safe to set on a release? Two narrower values, three runs each:

| `MIRRORD_LOG` | Stall | `Popen()` max | Child stderr max | Layer log files |
|---|---|---|---|---|
| `mirrord=trace` (above) | yes, 3/3 | 30,029 ms | 114,198 B | full trace |
| `mirrord=info,kube_client::client::builder=debug,utils_win::diagnostics::monitor::server=debug` | **yes, 3/3** | 30,018 ms | 8,671 B | info lines |
| `kube_client::client::builder=debug,utils_win::diagnostics::monitor::server=debug` (no `mirrord` target) | no | 26 ms | 296 B (the "initializing file logger" line only) | **0 B, every one** |
| unset (above) | no | 193 ms | 226 B | info lines (the file's own default) |

```text
  verdict: 3.289.0 MIRRORD_LOG=mirrord=info,kube_client::client::builder=debug,utils_win::diagnostics::monitor::server=debug: stall: yes, Popen max 30018 ms, stderr max 8671 B, mirrord exit=0
  checks: no stall: FAIL; app output identical to no mirrord (0/3): FAIL; pre-ready event in own log file (3/3): pass
  verdict: 3.289.0 MIRRORD_LOG=kube_client::client::builder=debug,utils_win::diagnostics::monitor::server=debug: stall: no, Popen max 26 ms, stderr max 296 B, mirrord exit=0
  checks: no stall: pass; app output identical to no mirrord (0/3): FAIL; pre-ready event in own log file (0/3): FAIL
```

- **Info level is enough to stall.** In run 1, the info lines the layer wrote while loading reached byte 4,192 of the child's stderr, just past the pipe's 4,096. The write that crossed it waited 29.996 s. How close a run gets depends on the log path's length (it's in the first line) and on how many lines the layer writes while loading (inferred), so info may fit on one machine and stall on another.
- **Without a `mirrord` target there's no stall, but no layer log either.** `MIRRORD_LOG` also replaces the file sink's own default ([`mirrord=info`](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/logging.rs#L94)), so every layer log file stayed at 0 B.
- **So no `MIRRORD_LOG` value is a safe capture recipe on a release.** Each one either puts layer lines on the app's stderr or empties the layer's files. Leaving it unset keeps the layer's info-level files and the one small line.

### Across versions (seen, 2026-12-10)

An earlier version of `run.py` (same runs, without the `checks:` line), three runs per case:

| Version | `MIRRORD_LOG` | Stall | `Popen()` max | Child stderr max |
|---|---|---|---|---|
| 3.289.0 | `mirrord=trace` | yes, 3/3 | 30,026 ms | 112,325 B |
| 3.289.0 | unset | no | 29 ms | 270 B |
| 3.271.0 | `mirrord=trace` | yes, 3/3 | 30,023 ms | 112,089 B |
| 3.271.0 | unset | no | 27 ms | 270 B |
| 3.270.0 | `mirrord=trace` | no, but PowerShell's output is lost | 35 ms | 0 B |
| 3.270.0 | unset | no, but PowerShell's output is lost | 26 ms | 0 B |

```text
  verdict: 3.289.0 MIRRORD_LOG=mirrord=trace: stall: yes, Popen max 30026 ms, stderr max 112325 B, mirrord exit=0
  verdict: 3.289.0 MIRRORD_LOG=unset: stall: no, Popen max 29 ms, stderr max 270 B, mirrord exit=0
  verdict: 3.271.0 MIRRORD_LOG=mirrord=trace: stall: yes, Popen max 30023 ms, stderr max 112089 B, mirrord exit=0
  verdict: 3.271.0 MIRRORD_LOG=unset: stall: no, Popen max 27 ms, stderr max 270 B, mirrord exit=0
  verdict: 3.270.0 MIRRORD_LOG=mirrord=trace: stall: no, Popen max 35 ms, stderr max 0 B, mirrord exit=0
  verdict: 3.270.0 MIRRORD_LOG=unset: stall: no, Popen max 26 ms, stderr max 0 B, mirrord exit=0
```

On 3.270.0 every child printed `stdout=''`: PowerShell's `ok` never reached the pipe, because that build's `CreateProcess` hook didn't hand the caller's pipes to the child at all. Nothing, mirrord's text included, could fill the pipe, so it can't show whether the bug was there. See "Dead ends".

### The debugger proof (seen, 3.289.0, trace)

Taken during a stall with a noninvasive `cdb` attach (`~*k`, then detach), from a debugger session manager. The plain `cdb` equivalent is `cdb -pv -p <pid> -c "~*k; qd"` (that exact form not run). The release ships no PDB, so layer frames show only the nearest export (`mirrord_stork_marker+…`).

**Child PowerShell, thread 1, the remote `LoadLibraryW` thread.** It's writing, inside `DllMain`, inside the loader:

```text
   1  Id: d0c.27a8 Suspend: 1 Teb: 0000000e`6cb7c000 Unfrozen
Child-SP          RetAddr               Call Site
0000000e`6cc79be8 00007ff9`dc45457d     ntdll!NtWriteFile+0x14
0000000e`6cc79bf0 00007ff9`524fe2eb     KERNELBASE!WriteFile+0x8d
0000000e`6cc79c60 00007ff9`524f590b     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x2925b
0000000e`6cc79cf0 00007ff9`524fbbfd     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x2087b
0000000e`6cc79e30 00007ff9`524fd27a     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x26b6d
0000000e`6cc79ed0 00007ff9`529a56b1     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x281ea
0000000e`6cc79f30 00007ff9`52530f7b     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x4d0621
0000000e`6cc79f80 00007ff9`52532548     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x5beeb
0000000e`6cc79ff0 00007ff9`52533cff     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x5d4b8
0000000e`6cc7b580 00007ff9`524cb827     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x5ec6f
0000000e`6cc7d5f0 00007ff9`52a5d726     7749018475879534026_libmirrord_layer!DllMain+0xc27
0000000e`6cc7f420 00007ff9`df31147a     7749018475879534026_libmirrord_layer!aws_lc_0_44_0_jent_entropy_switch_notime_impl+0x11366
0000000e`6cc7f480 00007ff9`df20b2e3     ntdll!LdrpCallInitRoutineInternal+0x22
0000000e`6cc7f4b0 00007ff9`df208e1c     ntdll!LdrpCallInitRoutine+0x93
0000000e`6cc7f780 00007ff9`df26e8fa     ntdll!LdrpInitializeNode+0x19c
0000000e`6cc7f890 00007ff9`df26da6b     ntdll!LdrpInitializeGraphRecurse+0x6a
0000000e`6cc7f8d0 00007ff9`df21aad4     ntdll!LdrpPrepareModuleForExecution+0xef
0000000e`6cc7f910 00007ff9`df21a6e0     ntdll!LdrpLoadDllInternal+0x284
0000000e`6cc7f9a0 00007ff9`df22e6c0     ntdll!LdrpLoadDll+0x100
0000000e`6cc7fb70 00007ff9`dc3b962f     ntdll!LdrLoadDll+0x170
0000000e`6cc7fc60 00007ff9`dcebdda7     KERNELBASE!LoadLibraryExW+0xff
0000000e`6cc7fcd0 00007ff9`df2b9c6c     KERNEL32!BaseThreadInitThunk+0x17
0000000e`6cc7fd00 00000000`00000000     ntdll!RtlUserThreadStart+0x2c
```

Its main thread (thread 0) was still at `ntdll!RtlUserThreadStart`: the process hadn't started running its own code yet.

**The handle being written is the child's stderr.** On the next stalled child, the first argument of `NtWriteFile` (`rcx`) equals `StandardError` in the process parameters:

```text
ntdll!NtWriteFile+0x14:
00007ff9`df3564f4 c3              ret
r10=00007ff9cb9f0000 rcx=0000000000000290 rdx=0000000000000000 r8=00007ff952aaa0e8
((ntdll!_PEB*)@$peb)->ProcessParameters->StandardError : 0x290 [Type: void *]
((ntdll!_PEB*)@$peb)->ProcessParameters->StandardOutput : 0x1d4 [Type: void *]
```

```text
Handle 290
  Type         	File
  Attributes   	0
  GrantedAccess	0x120196:
         ReadControl,Synch
         Write/Add,Append/SubDir/CreatePipe,WriteEA,ReadAttr,WriteAttr
  HandleCount  	3
  PointerCount 	65341
  No Object Specific Information available
```

**The parent Python, thread 0, is inside `CreateProcessW`,** in mirrord's hook, waiting (first 11 frames; the rest are Python's interpreter):

```text
.  0  Id: 4a40.7bc8 Suspend: 1 Teb: 00000062`da986000 Unfrozen
Child-SP          RetAddr               Call Site
00000062`dabedb68 00007ff9`524c3497     ntdll!NtWaitForSingleObject+0x14
00000062`dabedb70 00007ff9`dc3b427f     7749018475879534026_libmirrord_layer+0x73497
00000062`dabedbb0 00007ff9`525a0ff8     KERNELBASE!WaitForSingleObjectEx+0xaf
00000062`dabedc50 00007ff9`524d5449     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0xcbf68
00000062`dabeddc0 00007ff9`524ac6bb     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x3b9
00000062`dabee040 00007ff9`524f2b4a     7749018475879534026_libmirrord_layer+0x5c6bb
00000062`dabee600 00007ff9`dc40b6e6     7749018475879534026_libmirrord_layer!mirrord_stork_marker+0x1daba
00000062`dabee950 00007ff9`dcecc884     KERNELBASE!CreateProcessW+0x66
00000062`dabee9c0 00007ff9`55a4389b     KERNEL32!CreateProcessWStub+0x54
00000062`dabeea20 00007ff9`55a436d5     python311!PyInterpreterState_GetConfigCopy+0x2cf
00000062`dabeeb40 00007ff9`559d53dc     python311!PyInterpreterState_GetConfigCopy+0x109
```

### Why that write blocks (seen)

- **The pipe holds 4,096 bytes.** A single write into a fresh pipe made the way Python's `subprocess` makes it (`CreatePipe` with size 0) returns at 4,096 bytes and blocks at 4,097, with no reader.
- **The trace line that blocks is ~5 KB.** In run 1 above, the `layer configuration` line starts at byte 1,290 of the child's stderr and is 4,942 bytes long. 1,290 + 4,942 = 6,232, past 4,096. The next line in the child's log file is 30 s later.
- **Without `MIRRORD_LOG`, the one line is 226 B.** It fits, so nothing blocks.

### The crash report it leaves (seen, 3.289.0, trace)

Excerpt, path scrubbed. The child named here came up after the stall and exited 0:

```text
mirrord's layer failed to initialize in powershell.exe (pid 17844).
Reason: Loading the layer into this process did not finish in time (the remote thread timed out; outcome pending; do not retry). It may still come up, or the process may stall on its first remote call. Its layer log is in <output>\3.289.0-log-mirrord_trace-lvfgd0aw.
mirrord version: 3.289.0

Process tree:
mirrord(5192)
└─ python(8200) [parent]
   └─ powershell.exe(17844) [child (layer failed to start)] ✗ failed to start
```

## What a fixed build changes

A fixed build never writes to the app's stdio from the layer: layer lines go to the layer's log file, and the CLI shows them. Pass means all six below.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="layer-output-after-fix.dark.png">
  <img alt="Today the layer writes to the app's stderr; after the fix every line goes to the layer's own file, and a relay in the CLI shows them" src="layer-output-after-fix.light.png">
</picture>

| # | Criterion | In `run.py`? |
|---|---|---|
| 1 | **No stall:** every `Popen()` under 10 s, with `MIRRORD_LOG=mirrord=trace` too. | **Checked** (`no stall`) |
| 2 | **App output untouched:** each child's stdout and stderr are byte-identical to the run without mirrord (`ok\r\n`, and 0 B). | **Checked** (`app output identical to no mirrord`) |
| 3 | **Nothing lost:** the layer's first `DllMain` line (`layer loading`) is in that child's own log file. A build that silently stopped logging would pass 1 and 2 and fail this. | **Checked** (`pre-ready event in own log file`); the file is matched by pid in its name or text, searched recursively under the case folder |
| 4 | **The user still sees the layer's lines:** with `MIRRORD_LOG` set, mirrord's own output shows each child's layer lines, tagged `<time> <process>[<pid>]`. | **Checked** in cases with `MIRRORD_LOG` set (`layer lines shown by mirrord`): at least one line per child in `console.txt` |
| 5 | **A child killed before the layer is ready keeps its log lines** in its file. | **Checked** with `--kill-before-ready`: `MIRRORD_LAYER_WAIT_FOR_DEBUGGER=powershell` holds PowerShell's layer in its startup, the script kills it there, and checks that its log file holds the layer's "waiting for debugger" line |
| 6 | **Two sessions sharing one log folder** (the same `MIRRORD_LAYER_LOG_PATH`) **each show only their own lines.** | **Checked** with `--shared-folder`: two trace sessions at once, one log folder; each `console.txt` shows its own children's lines and none of the other session's |

With a fixed build, every case should end with all its checks passing, like this:

```text
  verdict: <version> MIRRORD_LOG=mirrord=trace: stall: no, Popen max <well under 1000> ms, stderr max 0 B, mirrord exit=0
  checks: no stall: pass; app output identical to no mirrord (3/3): pass; pre-ready event in own log file (3/3): pass; layer lines shown by mirrord (3/3): pass
  ...
summary: 4/4 cases pass every check
```

…and the "layer failed to initialize" report shouldn't appear.

**Against a local build:** build mirrord's CLI with its layer embedded (`cargo xtask build-cli --platform windows` in a mirrord checkout), then pass the `mirrord.exe` it produced under `target\`:

```powershell
uv run --script run.py <mirrord checkout>\target\debug\mirrord.exe
```

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="pipe-deadlock.dark.png">
  <img alt="The wait cycle: the app waits in CreateProcess, mirrord's hook waits for the layer's load thread, DllMain waits on a full stderr pipe, and the pipe waits for the app to read" src="pipe-deadlock.light.png">
</picture>

1. **The app** (`parent.py`) calls `subprocess.Popen(["powershell", …], stdout=PIPE, stderr=PIPE)`, then `communicate()`. That's correct Python: `communicate()` reads both pipes, but only once `Popen()` has returned.
2. **mirrord's `CreateProcess` hook** creates PowerShell suspended and loads the layer with a remote `LoadLibraryW` thread. It waits for that thread for up to 30 s before `CreateProcess` returns to Python ([`DEFAULT_REMOTE_WAIT`](https://github.com/metalbear-co/stork/blob/a88686e764145be5d1d8f81d4be5bfb4ed217d89/src/injector/mod.rs#L7), [the wait](https://github.com/metalbear-co/stork/blob/a88686e764145be5d1d8f81d4be5bfb4ed217d89/src/strategy/load_library.rs#L39); mirrord 3.289.0 pins stork at `a88686e`).
3. **In the child, `DllMain` installs the log sinks** ([`init_tracing_sinks`](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-win/src/lib.rs#L129), from [`dll_attach`](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-win/src/lib.rs#L329)). One sink writes to the file, the other to the process's stderr handle ([the stderr sink](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/logging.rs#L697-L706), filtered by `MIRRORD_LOG`). That handle is Python's pipe.
4. **The stderr writer is a synchronous `WriteFile`** on `GetStdHandle(STD_ERROR_HANDLE)` ([`StderrHandle::write`](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/logging.rs#L166-L183)). The ~5 KB [`layer configuration` trace line](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/setup.rs#L207) doesn't fit in the 4 KB pipe, so the write blocks, inside `DllMain`.
5. **Nobody can read the pipe:** Python is still inside `CreateProcess`, which waits on the thread that's blocked. After 30 s the hook gives up ([the "did not finish in time" branch](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/process/windows/execution/mod.rs#L804-L814)), files the crash report, and returns. Python reads, the write completes, and the child starts.

So it's the classic pipe deadlock, with mirrord in every role: mirrord is the writer, the reason nobody reads, and the 30 s timeout that breaks the tie.

Without `MIRRORD_LOG`, the stderr sink is filtered to nothing. One line still reaches stderr in every process: the ["initializing file logger" line](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/logging.rs#L789-L792), written through [`report_to_stderr`](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/logging.rs#L542-L551). It's small enough to fit.

Since 3.271.0 ([`6133424`](https://github.com/metalbear-co/mirrord/commit/613342408ab63e1b4e81a3fcb2b2ac6f314296df), "install the layer synchronously and loader-lock-safely"), this setup runs inside `DllMain`. Before it, setup ran on a worker thread, so `DllMain` returned and the inject wait ended; a blocked write would have stalled only that worker (read in source, not run: see "Dead ends").

Any parent that reads a child's pipes only after the create call returns can hit this. Python's `subprocess` is shown here. Node's `child_process` and .NET's `Process` with redirected output likely start reading at the same point, but that's unchecked.

## Cleanup

- **Processes:** none outlive the script; the job ends the whole tree when it closes, also on a timeout or an error.
- **Desktop:** closed when each launch ends.
- **Files:** delete `cases\` (or your `--output-dir`). Everything mirrord wrote, the layer DLL it extracts into `%TEMP%` included, is in there.
- **Binaries:** delete `bin\` when done.

## Dead ends

<details>
<summary>3.270.0 as the "before" run: it doesn't stall, but only because the app's output is lost</summary>

3.270.0 set up the layer on a worker thread, so in theory it shouldn't stall. It doesn't, but it can't show that. Its `CreateProcess` hook replaced the caller's `hStdOutput` and `hStdError` with the parent's own `GetStdHandle` values ([`execution/mod.rs:422-428` at 3.270.0](https://github.com/metalbear-co/mirrord/blob/a5efbfd903145e489ec1cc5922f80e105f23b9e6/mirrord/layer-lib/src/process/windows/execution/mod.rs#L422-L428)), so Python's pipes were never handed to PowerShell. PowerShell's `ok` reached neither the pipe nor the root's output file (seen); where it went wasn't traced. Every run printed `stdout=''`, with or without `MIRRORD_LOG` (seen, 2026-12-10):

```text
  parent: run=1 pid=25656 popen_ms=28 total_ms=2941 rc=0 stdout='' stderr_bytes=0
  parent: run=2 pid=21860 popen_ms=26 total_ms=3023 rc=0 stdout='' stderr_bytes=0
  parent: run=3 pid=23380 popen_ms=35 total_ms=2988 rc=0 stdout='' stderr_bytes=0
  verdict: 3.270.0 MIRRORD_LOG=mirrord=trace: stall: no, Popen max 35 ms, stderr max 0 B, mirrord exit=0
```

So the regression boundary rests on the source change in 3.271.0 plus 3.271.0 stalling, not on a clean run of 3.270.0.

</details>
