# Building one kube `Client` runs the exec credential helper three times

`kube::Client::try_from(config)` runs the kubeconfig's exec credential helper 3 times with kube's default `rustls-tls` feature, and 2 times without a TLS stack, where one run would give it everything it needs.

## What it shows

- **The exec credential helper** is the program in a kubeconfig's `users[].user.exec` (for example `kubelogin get-token`, `aws eks get-token`, `gke-gcloud-auth-plugin`). The client runs it to get a token or a client certificate.
- **Each run is a full process start.** Cloud login helpers often take a second or more per run, so building one client costs three times that.
- **The three runs ask the same question three times:** the token, "did it return a client certificate?", and that certificate's expiry. Details in [How it works](#how-it-works).
- **No cluster is needed.** Building a client sends no request; the program counts helper runs during the build only.

## Requirements

- Any OS. Run here on Windows 11.
- Rust 1.95 or newer (kube 5.3.0's minimum). Run here with `rustc 1.98.0`.
- Network access for the first `cargo` build (crates.io).

## Run it

From this folder:

```sh
cargo run                            # kube's default TLS stack (rustls-tls)
cargo run --no-default-features      # no TLS stack
cargo run -- 2000                    # make each helper run take 2 s instead of 0.5 s
```

The program is its own helper: the kubeconfig it writes points `exec.command` back at itself.

## Version it was run against

| Crate | Version | Source |
|---|---|---|
| `kube` | 5.3.0, pinned with `=5.3.0` in `Cargo.toml` and in `Cargo.lock` | crates.io, tag `5.3.0` = commit [`24f900a`](https://github.com/kube-rs/kube/commit/24f900ab1dc4f0372bc6fa9ebf17f93590a23026) |
| `kube` `main` | [`7ebcf95`](https://github.com/kube-rs/kube/commit/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a) (2026-12-05) | Differs from `5.3.0` only in `CHANGELOG.md`, so the result holds for `main` too |

## Expected vs actual

| Build | Expected helper runs | Actual (seen) | Time with a 0.5 s helper |
|---|---:|---:|---:|
| `rustls-tls` (default) | 1 | **3** | 1.52 s |
| no TLS stack | 1 | **2** | 1.02 s |

Real output, Windows 11:

```text
> cargo run -q
kube 5.3.0, TLS stack: rustls-tls, helper sleeps 500 ms per run
built one kube::Client in 1.52 s
exec helper runs: 3

> cargo run -q --no-default-features
kube 5.3.0, TLS stack: none, helper sleeps 500 ms per run
built one kube::Client in 1.02 s
exec helper runs: 2
```

## What a fixed build changes

A fixed kube resolves the auth info once per client build and reuses the result for the token, the TLS client identity, and the certificate expiry. The output becomes:

```text
exec helper runs: 1
```

for both builds, and the build time drops to one helper run (about 0.5 s here).

To try a local kube checkout, replace the `kube` line in `Cargo.toml` with:

```toml
kube = { path = "<your kube checkout>/kube", default-features = false, features = ["client"] }
```

## How it works

`Auth::try_from` runs the helper every time it's called on an exec-based `AuthInfo` ([`auth/mod.rs:344`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/auth/mod.rs#L344), which calls `auth_exec`). One client build, `make_generic_builder`, reaches it three times. Links are to `main` at `7ebcf95`.

| # | Call | Wants | Since |
|---|---|---|---|
| 1 | [`builder.rs:323`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/builder.rs#L323) `config.auth_layer()` → [`config_ext.rs:353`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/config_ext.rs#L353) | the bearer token | always |
| 2 | [`builder.rs:332`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/builder.rs#L332) → `rustls_client_config` → [`config_ext.rs:416`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/config_ext.rs#L416) `exec_identity_pem()` | did the helper return a client certificate? Only with a TLS stack. | [#1089](https://github.com/kube-rs/kube/pull/1089) |
| 3 | [`builder.rs:427`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/builder.rs#L427) `config.exec_identity_pem()` | only that certificate's expiry, for `Client::with_valid_until` | [#1707](https://github.com/kube-rs/kube/pull/1707) |

`exec_identity_pem` ([`config_ext.rs:549`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/config_ext.rs#L549)) calls `Auth::try_from` again each time, so calls 2 and 3 each run the helper. The closed draft [#1676](https://github.com/kube-rs/kube/pull/1676) weighed this cost as its "Option 3" ("inefficient as we are calling the `exec_identity_pem` function twice as this is a blocking system call").

Two more paths, **read in the source but not run here:**

- **`openssl-tls`** reaches the same check through `openssl_ssl_connector_builder` ([`config_ext.rs:473`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/config_ext.rs#L473)), so it should also be 3.
- **An `https://` proxy** in the kubeconfig builds one more TLS connector for the proxy ([`builder.rs:273`](https://github.com/kube-rs/kube/blob/7ebcf95ce64e9098da4a86e6f697af345f2d5a7a/kube-client/src/client/builder.rs#L273)), which should make it 4.

> The runs can even disagree (from reading the code, not run here): a helper that returns a fresh certificate each time hands the TLS identity from run 2 and the expiry from run 3, which belong to different certificates.

## Cleanup

The program deletes its temp folder (`kube-exec-helper-runs-<pid>` under the OS temp folder) before it exits. `cargo clean` removes the build.
