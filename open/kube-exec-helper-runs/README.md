# One mirrord session runs the kubeconfig's credential helper 9 to 12 times

A `mirrord exec` session runs the kubeconfig's exec credential helper 9 times, and `mirrord up` with one service 12 times (plus 9 per extra service), where a user logging in once would expect 1.

## What it shows

- **The exec credential helper** is the program in a kubeconfig's `users[].user.exec`, for example `kubelogin get-token` on Azure AD clusters. A kube client runs it to get a token.
- **Each run is a new process.** With a helper that takes 2 s (about what `kubelogin` → `az` takes on Windows), the runs alone add 18 s to `exec` and 24 s to `up`.
- **Where the runs come from:** each kube client build runs the helper 3 times, and mirrord builds clients in several processes: the CLI, the **internal proxy** (mirrord's local process that talks to the cluster for the app), and under `mirrord up`, the parent plus each service's own `mirrord exec`.
- **Login prompts repeat:** the fake helper prints a device-code style "To sign in…" line on every run, as `kubelogin --login devicecode` does. The CLI shows it 6 times for `exec`. The internal proxy's 3 prompts go to a pipe the CLI reads only after the proxy is up.

No cluster: a fake Kubernetes API server and a fake mirrord operator run on 127.0.0.1.

## Requirements

- Windows (run on Windows 11). No admin.
- [uv](https://docs.astral.sh/uv/) (it fetches Python 3.11+ and `cryptography` for the script). Or Python 3.11+ with `pip install cryptography`, then `python` instead of `uv run`.
- A mirrord release `mirrord.exe` (below).

## Run it

From this folder, with `mirrord.exe` downloaded next to it:

```powershell
curl.exe -LO https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe
uv run kube_helper_runs.py .\mirrord.exe exec-operator
```

| Scenario | What runs | Takes about |
|---|---|---|
| `exec-operator` | `mirrord exec` with the fake operator | 45 s |
| `exec-oss` | `mirrord exec` without an operator | 15 s |
| `intproxy` | the internal proxy alone, with the environment `mirrord exec` gives it | 90 s |
| `up-operator` | `mirrord up` with one service, with the fake operator | 50 s |
| `up-oss` | `mirrord up` with one service, without an operator | 20 s |

`--delay 0.5` makes each helper run take 0.5 s instead of 2 s. Each run writes a folder under `runs/` with `report.json`, the CLI's stdout and stderr, and the helper log.

`--share-kube-credentials` turns on mirrord's `experimental.share_kube_credentials` (fix C below). In the `intproxy` scenario it also starts the run the proxy belongs to, a `mirrord exec` as in `exec-operator`, and hands the proxy that run's credential file, as `mirrord exec` does.

> The `exec` and `up` scenarios end in an error, on purpose. The fake operator accepts the session's websocket but doesn't speak mirrord's protocol, so the CLI gives up after 30 s ("timed out after 30.0s"); without an operator, the fake API has no Jobs API for the agent. By then every helper run before the internal proxy has happened. The `intproxy` scenario covers the proxy's own runs.

## Binary it was run against

| Version | SHA-256 of `mirrord.exe` | Download |
|---|---|---|
| 3.289.0 | `99006581f9b8e5704effec71567fc50cff00f0fdd09e8d27d3d86aef3a7d8dd3` | https://github.com/metalbear-co/mirrord/releases/download/3.289.0/mirrord.exe |
| 3.294.0 (`exec-operator` only) | `fbe30ed3ba378a6595c3f248532c97de42e722925dc7b525049419f1eef0cb2b` | https://github.com/metalbear-co/mirrord/releases/download/3.294.0/mirrord.exe |

## Expected vs actual

Helper runs per process, 2 s fake helper (seen, Windows 11, 2026-12-10). Every scenario was run on 3.289.0; `exec-operator` also on 3.294.0, with the same counts.

| Process | Expected | Actual |
|---|---:|---:|
| `mirrord exec` CLI, with operator | 1 for the whole session | **6** (`exec-operator`) |
| `mirrord exec` CLI, no operator | 1 for the whole session | **6** (`exec-oss`) |
| Internal proxy | 0 (reuse the session's login) | **3** (`intproxy`) |
| `mirrord up` parent | 1 for the whole session | **3** (`up-operator`, `up-oss`) |
| Each `up` service's `mirrord exec` | 0 | **6** |
| Each `up` service's internal proxy | 0 | **3** (as `intproxy`) |

| Session | Expected | Actual |
|---|---:|---:|
| `mirrord exec` | 1 | **9** = 6 + 3 |
| `mirrord up`, one service | 1 | **12** = 3 + 6 + 3 |
| each extra `up` service | 0 | **+9** |

> The proxy's 3 runs are measured with the `intproxy` scenario, since the fake operator can't take `exec` far enough to start a proxy. The session totals add the two.

`exec-operator` on 3.289.0:

```text
== exec-operator: exit 1 after 42.44 s
   CLI (the command run): 6 helper runs, 12.00 s in them
   total: 6 helper runs
   sign-in prompt lines the CLI printed: stdout 0, stderr 6
   helper @   0.08s pid=32436 CLI (the command run) interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   helper @   2.13s pid=36164 CLI (the command run) interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   helper @   4.19s pid=24636 CLI (the command run) interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   helper @   6.29s pid=1816 CLI (the command run) interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   helper @   8.34s pid=9352 CLI (the command run) interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   helper @  10.40s pid=21824 CLI (the command run) interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   api    @   6.24s GET /apis/operator.metalbear.co/v1/mirrordoperators/operator -> 200 auth=Bearer cert=False
   api    @   6.25s POST /apis/operator.metalbear.co/v1/mirrordoperators/operator/certificate -> 200 auth=Bearer cert=False
   api    @  12.41s GET /apis/operator.metalbear.co/v1/proxy/namespaces/default/targets/targetless -> 101 auth=Bearer cert=True
   api    @  12.41s GET /version -> 200 auth=Bearer cert=True
```

Read it as: three helper runs (0.08–6.2 s), then the operator check and the certificate request; three more runs (6.3–12.4 s), then the requests that carry the client certificate (`cert=True`). Each group of three is one kube client being built.

`up-operator` on 3.289.0 (the parent's 3, then the service's 6; the service's prompts reach `up`'s stdout as `svc:` lines):

```text
== up-operator: exit 1 after 48.8 s
   CLI (the command run): 3 helper runs, 6.00 s in them
   up service's exec: 6 helper runs, 12.00 s in them
   total: 9 helper runs
   sign-in prompt lines the CLI printed: stdout 6, stderr 3
```

`intproxy` on 3.289.0 (the proxy keeps waiting for an app, so the harness stops it at 90 s):

```text
== intproxy: stopped (still running at the 90 s limit) after 90.11 s
   internal proxy: 3 helper runs, 6.00 s in them
   total: 3 helper runs
   sign-in prompt lines the CLI printed: stdout 0, stderr 3
   helper @   0.06s pid=27588 internal proxy interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   helper @   2.11s pid=23156 internal proxy interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   helper @   4.16s pid=9408 internal proxy interactive=True handles={'stdin': 'null device', 'stdout': 'pipe', 'stderr': 'pipe'}
   api    @   6.22s GET /intproxy-only -> 101 auth=Bearer cert=True
```

`interactive=True` is `spec.interactive` in `KUBERNETES_EXEC_INFO`: kube tells the helper it may prompt, although its stdin is the null device.

## What a fixed build changes

Planned fixes, by phase, with the session totals this harness would show:

| Phase | Change | `exec` | `up`, one service |
|---|---|---:|---:|
| Today | | 9 | 12 |
| A | kube resolves auth once per client build (3 → 1 run per client) | 3 | 4 |
| B | one kube client per mirrord process | 2 | 3 |
| C (experimental flag) | the session's first process runs the real helper once and hands the token to its own child processes | 1 | 1 |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="credential-handdown.dark.png">
  <img alt="Phase C: mirrord up runs the real helper once, writes a user-only credential file, and passes its path as an argument to each service's exec and internal proxy, which read it through a shim" src="credential-handdown.light.png">
</picture>

Prompt fixes don't change the counts: the first login happens in the CLI's console before any child starts, and the internal proxy's startup stderr is shown live.

To run against a local build, pass its path instead of the release, for example `uv run kube_helper_runs.py <mirrord checkout>\bazel-bin\mirrord\cli\standalone\mirrord.exe exec-operator` after `bazel build //mirrord/cli:cli_standalone`.

With C (`--share-kube-credentials`), on a build of [metalbear-co/mirrord#5511](https://github.com/metalbear-co/mirrord/pull/5511) (seen, Windows 11, 2 s helper):

| Scenario | Helper runs | Where |
|---|---:|---|
| `exec-operator` | 1 | the CLI |
| `exec-oss` | 1 | the CLI |
| `intproxy` | 1 | the `mirrord exec` it belongs to; 0 in the proxy, which still reached the fake operator with the token |
| `up-operator` | 1 | the `up` parent; 0 in the service's `mirrord exec`, which still reached the fake operator with the token |
| `up-oss` | 1 | the `up` parent |

Each printed the sign-in line once.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="helper-runs-per-session.dark.png">
  <img alt="mirrord up with one service: the up parent, the service's exec and its internal proxy each build kube clients, and every client build runs the helper 3 times, 12 in total" src="helper-runs-per-session.light.png">
</picture>

| Piece | Role |
|---|---|
| `kube_helper_runs.py` | Starts the fake API on a random 127.0.0.1 port with a fresh self-signed certificate, writes a kubeconfig that trusts it, runs mirrord with only OS essentials in its environment (none of your own kubeconfig, mirrord config, credentials or proxies), and prints the report. |
| `fake_kubelogin.py` | The kubeconfig's exec helper. Logs each run (time, pid, which mirrord process by its environment, `spec.interactive`, what its stdin/stdout/stderr are), prints the sign-in line to stderr, sleeps, prints a token valid for one hour. |
| Fake operator | Answers the operator status object, signs the client certificate request, and accepts the session websocket. |

Where the clients are built, in mirrord's source (`main` at [`419d4b2`](https://github.com/metalbear-co/mirrord/tree/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f)):

| Process | Client builds |
|---|---|
| CLI, with operator | [`operator/src/client.rs:520`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/operator/src/client.rs#L520) (operator check), then [`:688`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/operator/src/client.rs#L688) rebuilds the whole client to add the certificate header |
| CLI, no operator | the same operator check, then [`kube/src/api/kubernetes.rs:68`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/kube/src/api/kubernetes.rs#L68) |
| Internal proxy | [`operator/src/client.rs:3862`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/operator/src/client.rs#L3862), inside [`connect_and_ping`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/cli/src/internal_proxy.rs#L374), before it prints its port ([`internal_proxy.rs:413`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/cli/src/internal_proxy.rs#L413)) |
| `up` parent | the operator check, [`cli/src/up/checks.rs:182`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/cli/src/up/checks.rs#L182) |

The internal proxy's stderr is a pipe the CLI reads into a queue ([`execution.rs:916-918`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/cli/src/execution.rs#L916-L918), [`:327`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/cli/src/execution.rs#L327)) and prints only after it has read the proxy's port line ([`:311-323`](https://github.com/metalbear-co/mirrord/blob/419d4b2e510eecf6ac222e71e5cdbf0ae3824f8f/mirrord/cli/src/execution.rs#L311-L323)). So a prompt the proxy's helper prints is shown only once that helper has already finished.

## Cleanup

Delete `runs/`. The script stops only the process tree it started (by pid) and leaves nothing running; mirrord's state goes into each run folder, not your home folder.

<details><summary>Dead ends</summary>

- **`interactiveMode: Never` in the kubeconfig** doesn't stop a `kubelogin` prompt: `kubelogin` reads only `apiVersion` from `KUBERNETES_EXEC_INFO`, and under `Never` kube captures the helper's stderr, so the prompt is hidden instead of shown.
- **The helper's own token cache** (for example `kubelogin --login devicecode`'s) stops repeat prompts but not the process starts; `kubelogin --login azurecli` has no cache of its own and starts `az` every run.

</details>
