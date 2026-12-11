# On Windows, mirrord can't write its layer when the layer's path is over 260 characters

**A mirrord CLI built from `main` after the Bazel move ([mirrord#5237](https://github.com/metalbear-co/mirrord/pull/5237)) fails with "Failed to extract mirrord-layer to … (os error 3)" when the layer's path is longer than 260 characters.** That happens with a long `TEMP`, or with `mirrord extract` into a deep folder, and it leaves an empty `mirrord` folder behind. mirrord 3.296.0 writes the same layer fine.

## What it shows

- **Writing the layer fails on `main`, and works on 3.296.0 and with the fix.** `mirrord exec`, the `mirrord-<id>` fallback folder and `mirrord extract` all fail the same way. (`run.py`, seen.)
- **The failing call is tempfile's persist.** `main` writes the layer to a temporary file and moves it into place with the `tempfile` crate. Creating and writing the temporary file go through Rust's `std`, which adds the `\\?\` long-path prefix itself. tempfile's Windows persist then calls `SetFileAttributesW` and `MoveFileExW` with the plain path, which fail past 260 characters. (`tempfile-probe/`, seen; upstream: [tempfile#444](https://github.com/Stebalien/tempfile/issues/444).)
- **The `\\?\` prefix fixes it.** The same persist works when the folder is given as `\\?\E:\…`. (`tempfile-probe/`, seen.)
- **Windows ignores a `TEMP` over 260 characters,** and falls back to the profile folder. So the case users hit is a `TEMP` of up to 260 characters, where the layer's path inside it passes 260. (`tempfile-probe/`, seen.)

Terms:

- **layer**: the DLL mirrord injects into your app; the CLI writes it to `<TEMP>\mirrord\` before it starts the app.
- **fallback folder**: when `<TEMP>\mirrord` is a file, the layer goes to `<TEMP>\mirrord-<id>` instead.
- **`MAX_PATH`**: 260 characters, the limit for plain paths in Win32 calls. A path that starts with `\\?\` isn't limited.

## Requirements

- Windows 10/11, x64.
- Python 3.13 and [uv](https://docs.astral.sh/uv/) for `run.py`.
- Rust (stable, edition 2024) for `tempfile-probe/`.
- No cluster: `run.py` runs mirrord in trace-only mode against an unused internal proxy address.

## Binaries it was run against

| Label | Binary | SHA-256 |
|---|---|---|
| `3.296.0` | the 3.296.0 release, `https://github.com/metalbear-co/mirrord/releases/download/3.296.0/mirrord.exe` | `dae5c7e9d12109622a460b1a97778e1fe15a7f89916cba8111ec8c67c18ff61e` |
| `main` | `main` at `6a75f9668d1c60a008f2db9f194c09341fca5105`, `bazel build //mirrord/cli:cli_standalone` | `1fe069bbd0d1ee110d9314f438d722036b7edcc0902242c5a5720ba1f70d4456` |
| `fixed` | the fix's branch, built the same way | `1ef6b1c0a7a33ca0092aabcae99be6d00992f90904271889da6da0fa21eeaf14` |

No release has the failure yet, so `main` is built from source. Check a binary with `(Get-FileHash .\mirrord.exe -Algorithm SHA256).Hash.ToLower()`.

## Part 1: mirrord with a long `TEMP`

```powershell
uv run --script run.py --label main <path to mirrord.exe>
```

Each case gets a folder under `cases/`, with a `TEMP` of exactly 250 characters (`--length`) inside it. The layer's path there is 296 characters.

### Output (seen, 2026-12-11)

`main`, all three cases fail, and the layer's folder is left empty:

```text
=== main exec: main-exec-7ysw08y0
TEMP is 250 characters
mirrord exit code: 1
  extracting layer
  Error:   × Failed to extract mirrord-layer to `E:\…\cases\main-exec-
  │ 7ysw08y0\temp\a-folder-that-makes-the-path-long\a-folder-that-makes-the-
  │ path-long\a-folder-that-makes-the-path-long\a-folder-that-makes-the-path-
  │ long\tttttttttttttt\mirrord\55f5ca437468e31b-libmirrord_layer.dll`: The
  │ system cannot find the path specified. (os error 3)
temp\…\tttttttttttttt holds:
  mirrord\  (0 entries) []

=== main fallback: main-fallback-pdb1lwuw
  …\mirrord is a file; extracting the layer to …\mirrord-55f5ca437468e31b instead
  Error:   × Failed to extract mirrord-layer to `E:\…
temp\…\tttttttttt holds:
  mirrord  (40 bytes)
  mirrord-55f5ca437468e31b\  (0 entries) []

=== main extract: main-extract-5onua2o0
mirrord exit code: 1
  Error:   × Failed to extract mirrord-layer to `E:\…\dest\…\ttttttt\libmirrord_layer.dll`: The
  │ system cannot find the path specified. (os error 3)
```

`3.296.0` and `fixed`, the layer is written and the program runs with it:

```text
=== fixed exec: fixed-exec-glyr7edr
TEMP is 250 characters
mirrord exit code: 0
  extracting layer
  layer extracted
  Running command: …\python.exe -c print('the program ran')
  the program ran
temp\…\ttttttttttttt holds:
  mirrord\  (1 entries) ['55f5ca437468e31b-libmirrord_layer.dll']
layer logs written: 1

=== fixed fallback: fixed-fallback-j16hishl
  layer extracted
  the program ran
temp\…\ttttttttt holds:
  mirrord  (40 bytes)
  mirrord-55f5ca437468e31b\  (1 entries) ['55f5ca437468e31b-libmirrord_layer.dll']

=== fixed extract: fixed-extract-anz12bzw
mirrord exit code: 0
  layer extracted
dest\…\tttttt holds:
  libmirrord_layer.dll  (18079232 bytes)
```

| Case | 3.296.0 | `main` | `fixed` |
|---|---|---|---|
| `exec` | runs | os error 3, empty `mirrord\` | runs |
| `fallback` | runs | os error 3, empty `mirrord-<id>\` | runs |
| `extract` | written | os error 3 | written |

## Part 2: the failing call, without mirrord

`tempfile-probe/` replays what `main`'s `write_layer` does, one call at a time, in a folder of over 280 characters. Then it does the same with a `\\?\` folder.

```powershell
cd tempfile-probe
cargo run -q -- <a short folder of yours>
cargo run -q --bin temp_dir_len -- run <a short folder of yours>
```

### Output (seen, 2026-12-11)

```text
directory (284 chars): E:/…\long-path-segment-0123456789\…\long-path-segment-0123456789
raw tempfile steps:
  ok   NamedTempFile::new_in: NamedTempFile("E:/…\\long-path-segment-0123456789\\.tmpGmXTxQ")
  temp path is 295 chars
  ok   std::fs::write(temp): ()
  FAIL SetFileAttributesW(temp, NORMAL): The system cannot find the path specified. (os error 3)
  FAIL MoveFileExW(temp, target, 0): The system cannot find the path specified. (os error 3)
tempfile persist_noclobber, raw directory:
  FAIL persist_noclobber: The system cannot find the path specified. (os error 3) (kind NotFound)
  target exists after: false
verbatim directory:
  ok   std::path::absolute: "E:\\…\\long-path-segment-0123456789"
  ok   persist_noclobber (first): ()
  FAIL persist_noclobber (second, target exists): Cannot create a file when that file already exists. (os error 183) (kind AlreadyExists)
  raw target exists: true, reads Some([108, 97, 121, 101, 114])
  directory entries: ["layer.dll"]
```

- **The temporary file is created and written:** both go through `std`.
- **`persist_noclobber` stops at `SetFileAttributesW`** on the temporary file, before it reaches `MoveFileExW`. Each of the two calls fails on its own with the plain path.
- **With a `\\?\` folder, the persist works,** and a second persist onto the same file still reports `AlreadyExists`, which mirrord treats as "the layer is already there".

`temp_dir_len`, which sets `TEMP` and `TMP` to folders of 255-264 characters and prints what `std::env::temp_dir()` returns:

```text
…
TEMP of 259 characters: used; temp_dir() is E:\…\tttt…tttt\
TEMP of 260 characters: used; temp_dir() is E:\…\tttt…tttt\
TEMP of 261 characters: ignored; temp_dir() is C:\Users\…\
TEMP of 262 characters: ignored; temp_dir() is C:\Users\…\
…
```

## The fix

The fixed build gives tempfile verbatim (`\\?\`) paths for the layer. See the mirrord pull request that links this folder.
