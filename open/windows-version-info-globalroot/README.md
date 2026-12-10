# A DLL's version info reads the same through `\\?\GLOBALROOT` and its NT path, from another process

**`GetFileVersionInfoW` returns the same `CompanyName` through a DLL's usual path and through `\\?\GLOBALROOT` plus the NT path `GetMappedFileNameW` gives, also when a second process does the read.** A bare `\Device\…` path, without the prefix, fails with error 2.

This is a design check, not a bug repro. It proves the mechanism for moving mirrord's Windows vendor scan out of the app's process.

## What it shows

- **The prefix works.** `\\?\GLOBALROOT\Device\HarddiskVolumeN\…` gives the same `CompanyName` as `C:\…`, for a Windows DLL, a third-party DLL, and a 32-bit DLL in `SysWOW64`.
- **Another process can use the path.** A child process given only the `\\?\GLOBALROOT` string reads the same value.
- **The prefix is required.** The bare NT path fails with `ERROR_FILE_NOT_FOUND` (2).

Terms:

- **vendor scan:** mirrord's Windows layer reads the `CompanyName` of every DLL loaded in the app, to spot security products in crash reports. Today it does that inside the app (`flag_security_modules` in `mirrord/utils-win/src/modules.rs`).
- **layer:** the DLL mirrord injects into your app; it hooks file, network and process calls.
- **NT path:** the kernel's name for a file, like `\Device\HarddiskVolume4\Windows\System32\kernel32.dll`. `GetMappedFileNameW` returns this form for a file mapped into memory, with no drive letter.
- **`\\?\GLOBALROOT`:** a Win32 path prefix that reaches the kernel's object namespace, where `\Device\…` names live.
- **helper process:** a separate process the plan starts once per session to read version info, so the app never runs those APIs.

## Requirements

- Windows 10/11, x64.
- Rust stable (run with 1.98.0). The `winapi` 0.3.9 crate, the same one mirrord's Windows code uses.
- Optional: any third-party DLL with a version resource. The run below used Git for Windows' `libcrypto-3-x64.dll`.

## Run it

From this folder:

```powershell
cargo run -q -- "C:\Program Files\Git\mingw64\bin\libcrypto-3-x64.dll"
```

Leave out the argument to skip the third-party case.

## Binary it was run against

None: this doesn't run mirrord. It copies the read steps of mirrord's `module_company` (`mirrord/utils-win/src/modules.rs:342`, the same at tag `3.289.0` and on `main` at `419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f`): `GetFileVersionInfoSizeW`, `GetFileVersionInfoW`, the first `\VarFileInfo\Translation` pair, then `CompanyName`.

Run on Windows 11 build 26300, x64, 2026-12-10.

## Expected vs actual

| Path form | Read by | `CompanyName` |
|---|---|---|
| kernel32, DOS path | this process | `Microsoft Corporation` |
| kernel32, `\\?\GLOBALROOT` + mapped NT path | this process | `Microsoft Corporation` |
| kernel32, `\\?\GLOBALROOT` + mapped NT path | helper process | `Microsoft Corporation` |
| third-party DLL, DOS path | this process | `The OpenSSL Project, https://www.openssl.org/` |
| third-party DLL, `\\?\GLOBALROOT` + mapped NT path | this process | same |
| third-party DLL, `\\?\GLOBALROOT` + mapped NT path | helper process | same |
| `SysWOW64\kernel32.dll`, `\\?\GLOBALROOT` + NT path | this process | `Microsoft Corporation` |
| kernel32, bare NT path, no prefix | this process | fails, error 2 |

"Expected" and "actual" agree here: this is the behavior the out-of-process scan relies on.

Output (seen, 2026-12-10):

```text
== kernel32: DOS path
   path: C:\Windows\System32\KERNEL32.DLL
   CompanyName: "Microsoft Corporation"
== kernel32: \\?\GLOBALROOT + mapped NT path
   path: \\?\GLOBALROOT\Device\HarddiskVolume4\Windows\System32\kernel32.dll
   CompanyName: "Microsoft Corporation"
== kernel32: \\?\GLOBALROOT + mapped NT path (read by helper process)
   path: \\?\GLOBALROOT\Device\HarddiskVolume4\Windows\System32\kernel32.dll
   CompanyName: "Microsoft Corporation"
== third-party: DOS path
   path: C:\Program Files\Git\mingw64\bin\libcrypto-3-x64.dll
   CompanyName: "The OpenSSL Project, https://www.openssl.org/"
== third-party: \\?\GLOBALROOT + mapped NT path
   path: \\?\GLOBALROOT\Device\HarddiskVolume4\Program Files\Git\mingw64\bin\libcrypto-3-x64.dll
   CompanyName: "The OpenSSL Project, https://www.openssl.org/"
== third-party: \\?\GLOBALROOT + mapped NT path (read by helper process)
   path: \\?\GLOBALROOT\Device\HarddiskVolume4\Program Files\Git\mingw64\bin\libcrypto-3-x64.dll
   CompanyName: "The OpenSSL Project, https://www.openssl.org/"
== SysWOW64 kernel32: \\?\GLOBALROOT + NT path
   path: \\?\GLOBALROOT\Device\HarddiskVolume4\Windows\SysWOW64\kernel32.dll
   CompanyName: "Microsoft Corporation"
== kernel32: bare NT path, no prefix
   path: \Device\HarddiskVolume4\Windows\System32\kernel32.dll
   failed: GetFileVersionInfoSizeW returned 0: The system cannot find the file specified. (os error 2)
```

## What a fixed build changes

Nothing to compare here; this folder backs the design. With the out-of-process scan in place:

- **The layer** lists its modules as today, turns each into its mapped NT path with `GetMappedFileNameW`, and sends the paths to the CLI's crash monitor.
- **One helper process per session** reads each new path as `\\?\GLOBALROOT` + NT path, as the "helper process" rows above do.
- **The app** no longer calls `GetFileVersionInfoSizeW`, `GetFileVersionInfoW` or `VerQueryValueW` for the scan.

## How it works

This program proves step 3 of the design below: a separate process can read a DLL's version info from the NT path the app's process reports.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="vendor-scan-out-of-process.dark.png">
  <img alt="Today the layer reads version info inside the app; after the fix it sends NT paths to the CLI's monitor, and a helper process reads them through \\?\GLOBALROOT" src="vendor-scan-out-of-process.light.png">
</picture>

`src/main.rs`, in order:

1. Finds kernel32's DOS path (`GetModuleFileNameW`) and its mapped NT path (`GetMappedFileNameW` at its base address).
2. Reads `CompanyName` through both, then starts itself as `read <path>` to read the `\\?\GLOBALROOT` form in a fresh process.
3. With an argument, maps that DLL as an image resource (`LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE`, so none of its code runs) and repeats steps 1-2 for it.
4. Builds the `SysWOW64\kernel32.dll` path on the same volume device and reads it.
5. Tries the bare NT path, to show the prefix is needed.

## Not tried

- **Network shares, `SUBST` drives and mounted VHDs.** `GetMappedFileNameW` likely names those with other device prefixes than `\Device\HarddiskVolumeN`. Whether `\\?\GLOBALROOT` reaches them from the helper, and under which logon session, is unchecked.
- **A module loaded normally by the loader in a third-party process.** The third-party case here maps the DLL as an image resource in this process. The kernel32 case is a real loader mapping.
- **Security products reacting to the helper.** A process reading many security vendors' DLLs might itself be flagged. No machine here has one installed.

## Cleanup

`cargo clean`, or delete `target/`. The program writes nothing else.
