# `mirrord dump` refuses to run on Windows

**`mirrord dump` prints a target's incoming traffic on Linux and macOS, but on Windows it exits with "not currently supported" before doing anything.** It's the quickest way to see which headers reach a pod, so Windows users lose a key diagnostic.

## What it shows

- **`mirrord dump`** subscribes to a workload's ports in mirror mode and prints each request, without stealing traffic or starting a local app.
- **On Windows the CLI rejects the command** before any of that ([source at 3.289.0](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/cli/src/main.rs#L1278-L1280)).

## Requirements

Windows 10/11 x64 and a release `mirrord.exe`. The rejection happens before any cluster access, so any target name shows it.

## Binary it was run against

| Version | SHA-256 | Download |
|---|---|---|
| 3.289.0 | `99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3` | `https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe` |
| 3.294.0 | `fbe30ed3ba378a6595c3f248532c97de42e722925dc7b525049419f1eef0cb2b` | `https://github.com/metalbear-co/mirrord/releases/download/3.294.0/mirrord.exe` |

## Run it

```powershell
.\mirrord.exe dump --target pod/any-pod --ports 8080
"exit=$LASTEXITCODE"
```

## Expected vs actual (seen on both releases; re-run on 3.289.0 with a made-up target on 2026-12-10, same output)

**Expected** (Linux, 3.289.0): the CLI connects and prints each request to port 8080, headers included.

**Actual** (Windows):

```text
Error:   × The 'dump' command is not currently supported on Windows
exit=1
```

## What a fixed build changes

[metalbear-co/mirrord#5461](https://github.com/metalbear-co/mirrord/pull/5461) enables `dump` on Windows. With that build, the same command connects and prints traffic as on Linux; it needs a real target and cluster access.

## Cleanup

None.
