# On Windows, mirrord reads the pod's service-account token from the local disk

**Under `fs.mode: localwithoverrides`, mirrord on Linux and macOS reads `/var/run/secrets` from the pod by default, but on Windows that default list is empty.** So a Windows app that follows `AZURE_FEDERATED_TOKEN_FILE` (or any projected service-account token) opens `C:\var\run\secrets\…` on the laptop, finds nothing, and can't authenticate as the workload.

## What it shows

- **The path matches, the list is empty.** The Windows open hook turns `\??\C:\var\run\secrets\…` into `/var/run/secrets/…` correctly, and both the Unix default pattern and a user pattern match it. Today's Windows default list has no entry, so the file is read locally. (`path-filter/`, no cluster.)
- **`feature.magic.auto_mount` hides the gap for pod targets.** It adds the target's volume mounts to `fs.read_only`, so a **pod** target with the token mount reads it remotely. Turn it off, as a stand-in for a Deployment whose token mount is injected at admission (next point), and the read goes local and fails. (`configs/`, needs a cluster.)
- **Why a Deployment target hits it:** `auto_mount` reads the pod spec from the workload's **template** for Deployment, StatefulSet, Rollout and Job targets. Workload-identity webhooks add the token mount to the Pod at admission, so the template doesn't have it. (Read in source, not run: our cluster has no such webhook.)
- **The workaround works:** `fs.read_only: ["^/var/run/secrets/.*"]` makes the read remote again.

Terms:

- **layer**: the DLL mirrord injects into your app; it hooks file, network and process calls.
- **`localwithoverrides`**: files are read locally unless a pattern (yours or a default) says remote.
- **default remote list**: `read_remote_by_default.rs`, the patterns read from the pod even when you didn't list them.
- **`auto_mount`**: `feature.magic.auto_mount`, on by default since 3.213.0; adds the target container's volume mount paths to `fs.read_only`.

## Requirements

- Windows 10/11, x64.
- Part 1: Rust (stable, edition 2024). No cluster.
- Part 2: Python 3.11+, `kubectl` access to a cluster namespace you own, and `mirrord.exe` (any release up to at least 3.294.0).

## Binary it was run against

| | |
|---|---|
| Version | mirrord 3.289.0, Windows x64 |
| SHA-256 | `99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3` |
| Download | `https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe` |

Check it before running: `(Get-FileHash .\mirrord.exe -Algorithm SHA256).Hash.ToLower()`.

Part 1 copies mirrord's own source from `main` at `419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f`; the same lists are in 3.289.0.

## Part 1: the path filter, without a cluster

`path-filter/` runs mirrord's own path conversion and pattern matching on the token path, as the Windows open hook sees it.

- `src/str_win.rs`, `src/pattern_path.rs`, `src/unix_read_remote_by_default.rs` and `src/windows_read_remote_by_default.rs` are copied **unchanged** from mirrord (MIT, see `MIRRORD-LICENSE`).
- `src/main.rs` copies `is_nt_path_disk_path` and the body of `FileFilter::check` unchanged, with small stand-ins for the config types. Each copied item names its source line.

```powershell
cd path-filter
cargo run -q
```

### Output (seen, 2026-12-10)

The token path, as `NtCreateFile` receives it:

```text
input: \??\C:\var\run\secrets\azure\tokens\azure-identity-token
  is_nt_path_disk_path: true
  PatternPath.path       = "/var/run/secrets/azure/tokens/azure-identity-token"
  PatternPath.with_drive = Some("C:/var/run/secrets/azure/tokens/azure-identity-token")
  ^/var/run/secrets/.*     is_match: true
  ^/var/run/secrets(/|$)   is_match: true
  check, localwithoverrides, Windows defaults (today): Some(Local(true))
  check, + read_only [^/var/run/secrets/.*] (workaround): Some(ReadOnly(false))
  check, Unix default list as Windows default (fix): Some(ReadOnly(true))
```

A control that must stay local:

```text
input: \??\C:\Users\x\file
  ...
  check, localwithoverrides, Windows defaults (today): Some(Local(true))
  check, + read_only [^/var/run/secrets/.*] (workaround): Some(Local(true))
  check, Unix default list as Windows default (fix): Some(Local(true))
```

| Filter | Token path | Meaning |
|---|---|---|
| Windows defaults (today) | `Local(true)` | read from the laptop, by default |
| Plus the user pattern (workaround) | `ReadOnly(false)` | read from the pod, because the user said so |
| Unix list as the Windows default (fix) | `ReadOnly(true)` | read from the pod, by default |

The same holds on `D:\` and for the `\\?\C:\` form. A path under `C:\Users` is unaffected.

## Part 2: a real session

1. Apply the pod: `kubectl -n <namespace> apply -f cluster/pod.yaml`, and wait until it's `Running`.
2. In each file in `configs/`, set both `namespace` values to yours.
3. From this folder, run each case:

```powershell
mirrord exec -f configs\a-defaults.json -- python probe.py
mirrord exec -f configs\a2-no-auto-mount.json -- python probe.py
mirrord exec -f configs\b-workaround.json -- python probe.py
```

To see where each open went, add `$env:MIRRORD_LOG = 'mirrord_layer_win::hooks::files::ops::open=trace'` and read the layer log the CLI names.

> The configs here are the ones we ran, minus our namespace, agent resource limits and `telemetry: false`.

### Output (seen, 2026-12-10, 3.289.0, no operator)

The token's first characters are redacted here; `probe.py` prints them so you can compare with `kubectl exec`.

| Case | `probe.py` says | Layer log says | Verdict |
|---|---|---|---|
| A: defaults, pod target | `read ok, first 20 chars: <redacted>` | `open.rs:324: … opened remote file handle for /var/run/secrets/azure/tokens/azure-identity-token` | remote, through `auto_mount` |
| A2: `auto_mount: false` | `read failed: FileNotFoundError(2, 'No such file or directory')` | `open.rs:208: nt_create_file_hook: reading "\??\C:\var\run\secrets\azure\tokens\azure-identity-token" locally!` | **local: the bug** |
| B: A2 + `read_only` workaround | `read ok, first 20 chars: <redacted>` | `open.rs:324: … opened remote file handle for …` | remote |

In every case, the two controls (`/etc/passwd`, `/etc/hostname`) were read locally and failed. That confirms `localwithoverrides` was in effect.

## What a fixed build changes

**The fix:** fill the Windows default list (`mirrord/layer-lib/src/file/windows/read_remote_by_default.rs`) with at least `^/run/secrets(/|$)` and `^/var/run/secrets(/|$)`.

- **Part 1:** point `src/windows_read_remote_by_default.rs` at the fixed file. The "today" line then prints `Some(ReadOnly(true))`.
- **Part 2:** case A2 prints `read ok`, and the layer log says `opened remote`, with no `read_only` in the config.

## How it works

1. Python opens `/var/run/secrets/…`; Windows makes it `\??\C:\var\run\secrets\…` (the current drive) before `NtCreateFile`.
2. The layer's open hook converts that to a `PatternPath` with `/var/run/secrets/…` and `C:/var/run/secrets/…`, and asks `FileFilter::check`.
3. `check` tries the user's lists, then the defaults. Under `localwithoverrides`, a path no pattern matches is local.
4. On Windows the default remote list is empty, so only `auto_mount` or a user pattern can make it remote.

## Cleanup

```powershell
kubectl -n <namespace> delete pod workload-identity-probe
```

mirrord's agent pods (`mirrord-agent-…`) exit on their own when the session ends.

<details>
<summary>Dead end: "the user's <code>fs</code> config just doesn't list the path"</summary>

That reads like a setup mistake, but the same config on Linux reads the token remotely, because the Unix default list has `^/var/run/secrets(/|$)`. The difference is the empty Windows list, not the config.

</details>

<details>
<summary>Dead end: "a Linux path can't match on Windows"</summary>

It does. Part 1 shows `PatternPath.path = "/var/run/secrets/…"` for the `\??\C:\…` form, and both patterns match. The only missing piece is a default entry.

</details>
