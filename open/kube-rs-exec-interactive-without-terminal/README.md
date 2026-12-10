# kube tells exec helpers they're interactive when there's no terminal

kube sets `spec.interactive: true` for an exec credential helper even when the process building the client has no terminal on stdin, where client-go says `false` (or, for `Always`, refuses to run the helper).

## What it shows

- **The exec credential helper** is the program in a kubeconfig's `users[].user.exec`. kube tells it whether it may prompt the user through `spec.interactive` in the `KUBERNETES_EXEC_INFO` environment variable.
- **kube's rule is "interactive unless `interactiveMode: Never`"**, whatever stdin is. client-go's rule for `IfAvailable` is "only if stdin is a terminal", and `Always` without a terminal is an error.
- **Why it matters:** a helper that trusts the flag can start a login prompt (a device code, a browser hand-off) in a process nobody is watching, and wait for an answer that never comes.
- **No cluster is needed.** Building a client runs the helper and sends no request.

## Requirements

- Any OS. Run here on Windows 11.
- Rust 1.95 or newer (kube 5.3.0's minimum). Run here with `rustc 1.98.0`.
- Network access for the first `cargo` build (crates.io).

## Run it

From this folder:

```sh
cargo run
```

The program runs itself once per `interactiveMode`, each time with stdin set to the null device, so the process that builds the client has no terminal. The helper is the program itself, too.

To see the same check with a terminal, run one case straight from an interactive shell: `cargo run -- build IfAvailable`.

## Version it was run against

| Crate | Version | Source |
|---|---|---|
| `kube` | 5.3.0, pinned with `=5.3.0` in `Cargo.toml` and in `Cargo.lock` | crates.io, tag `5.3.0` = commit [`24f900a`](https://github.com/kube-rs/kube/commit/24f900ab1dc4f0372bc6fa9ebf17f93590a23026) |
| `kube` `main` | [`7ebcf95`](https://github.com/kube-rs/kube/commit/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a) (2026-12-05) | Differs from `5.3.0` only in `CHANGELOG.md` |
| client-go, for "expected" | `kubernetes` `master` at [`b63bb47`](https://github.com/kubernetes/kubernetes/commit/b63bb470f728d1215ebf2aa9c11c91ca3cdcd210) | read, not run |

## Expected vs actual

No terminal on stdin. "Expected" is client-go's behavior; "actual" is kube's.

| `interactiveMode` | Expected (client-go) | Actual (kube 5.3.0, seen) |
|---|---|---|
| unset, with `v1beta1` (client-go defaults it to `IfAvailable`) | `false` | **`true`** |
| `IfAvailable` | `false` | **`true`** |
| `Always` | error "standard input is not a terminal", helper not run | **`true`**, helper run |
| `Never` | `false` | `false` |

Real output, Windows 11:

```text
> cargo run -q
mode         builder stdin is a terminal  helper stdin is a terminal  spec.interactive sent
unset        false                        false                       true
IfAvailable  false                        false                       true
Always       false                        false                       true
Never        false                        false                       false
```

## What a fixed build changes

With kube deciding as client-go does, the same run prints `false` for `unset` and `IfAvailable`, and the `Always` row reports that the build failed because stdin is not a terminal (the helper never runs). `Never` is unchanged. With a terminal, `unset`, `IfAvailable` and `Always` stay `true`.

To try a local kube checkout, replace the `kube` line in `Cargo.toml` with:

```toml
kube = { path = "<your kube checkout>/kube", default-features = false, features = ["client"] }
```

## How it works

| Where | What it does |
|---|---|
| kube [`auth/mod.rs:585`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/auth/mod.rs#L585) | `let interactive = auth.interactive_mode != Some(ExecInteractiveMode::Never);` then passes stdin and stderr through when `interactive`, and sends `spec.interactive` as that value. Introduced in [#1083](https://github.com/kube-rs/kube/pull/1083). |
| client-go [`exec.go:234-259`](https://github.com/kubernetes/kubernetes/blob/b63bb470f728d1215ebf2aa9c11c91ca3cdcd210/staging/src/k8s.io/client-go/plugin/pkg/client/auth/exec/exec.go#L234-L259) | `isInteractive`: `IfAvailable` → `isTerminal(stdin)`; `Always` → error when stdin isn't a terminal; `Never` → `false`. |
| client-go [`defaults.go:27-37`](https://github.com/kubernetes/kubernetes/blob/b63bb470f728d1215ebf2aa9c11c91ca3cdcd210/staging/src/k8s.io/client-go/tools/clientcmd/api/v1/defaults.go#L27-L37) | A missing `interactiveMode` becomes `IfAvailable` for `v1beta1`; `v1` must declare it. |

> One difference in the other direction: under `Never`, kube captures the helper's stderr (`Command::output()` with stderr not set), while client-go always passes stderr through. So under `Never` a helper's messages are hidden in kube.

## Cleanup

Each run deletes its temp folder (`kube-exec-interactive-<pid>` under the OS temp folder). `cargo clean` removes the build.
