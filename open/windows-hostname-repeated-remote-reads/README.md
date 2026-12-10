# On Windows, every `gethostname()` call reads the pod's `/etc/hostname` again

**With `feature.hostname: true`, mirrord on Windows asks the cluster for the pod's hostname on every call, and twice per call when the name is longer than 15 characters.** On Linux and macOS, the layer caches the first successful result per process. Eight `socket.gethostname()` calls in Python made 16 remote opens.

## What it shows

- **No per-process cache on Windows.** Each call opens, reads and closes `/etc/hostname` in the pod, a full round trip to the cluster each time.
- **Twice per call for long names.** CPython's `GetComputerNameExW` call retries with a bigger buffer when the name doesn't fit, and each try is a fresh remote read.
- **`hostname: false` makes zero remote opens**, which proves the count comes from the hostname hooks.

Terms:

- **layer**: the DLL mirrord injects into your app to hook its system calls.
- **agent**: mirrord's pod-side process; it does the file read in the target pod.
- **internal proxy**: mirrord's local process between the layer and the agent. Its trace log records every message the layer sends, which is what the script counts.

## Requirements

- Windows 10/11 x64, Python 3.11+ on `PATH`, PowerShell 5.1+.
- `kubectl` access to a namespace you own. No mirrord operator needed.
- A release `mirrord.exe`.

## Binary it was run against

| Version | SHA-256 | Download |
|---|---|---|
| 3.289.0 | `99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3` | `https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe` |
| 3.294.0 | `fbe30ed3ba378a6595c3f248532c97de42e722925dc7b525049419f1eef0cb2b` | `https://github.com/metalbear-co/mirrord/releases/download/3.294.0/mirrord.exe` |

Check it before running: `(Get-FileHash .\mirrord.exe -Algorithm SHA256).Hash.ToLower()`.

## Run it

Give the pod a name longer than 15 characters if you want the buffer retry (`hostname-probe` is 14; rename it in both `pod.yaml` and `-Target` to see the doubling).

```powershell
kubectl -n <namespace> apply -f pod.yaml
.\run.ps1 -Mirrord <path\to\mirrord.exe> -KubeContext <context> -Namespace <namespace> -Target pod/<pod-name>
```

The script writes each mode's config and internal proxy log into a `run-<guid>\` folder here.

## Expected vs actual (seen, 2026-12-07)

Python 3.11, 8 calls, a pod name longer than 15 characters, a remote cluster:

| Build | `hostname` | Remote `/etc/hostname` opens | Summed open-to-close time |
|---|---|---:|---:|
| Expected (a per-process cache, as on Linux/macOS) | on | **1** | one round trip |
| 3.289.0 | on | **16** | 7,236 ms |
| 3.289.0 | off | 0 | 0 ms |
| 3.294.0 | on | **16** | 7,793 ms |
| 3.294.0 | off | 0 | 0 ms |

The times depend on your network; only the counts matter.

## What a fixed build changes

[metalbear-co/mirrord#5459](https://github.com/metalbear-co/mirrord/pull/5459) caches the first successful file result per process. Overrides still win, and a failed read can be retried. With that build:

```text
Remote /etc/hostname opens: 1      (hostname: true)
Remote /etc/hostname opens: 0      (hostname: false)
```

The same with the `load-library`, `apc` and `iat` injection methods (from the PR's own testing).

## How it works

1. Python calls `GetComputerNameExW`. The layer's hook reads `/etc/hostname` through the agent ([source at 3.289.0](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer-lib/src/socket/hostname.rs#L82-L114)).
2. If the caller's buffer is too small, the hook reports the needed size, and the caller calls again. That's a second read.
3. Unix keeps the first good result ([source](https://github.com/metalbear-co/mirrord/blob/36b4dd0c13d703b5d3874d3b78165768bd211da4/mirrord/layer/src/socket/ops.rs#L921-L925)); Windows didn't.

## Cleanup

```powershell
kubectl -n <namespace> delete pod <pod-name>
Remove-Item -Recurse .\run-*
```
