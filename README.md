# mirrord repros

**Minimal, synthetic reproductions of mirrord bugs, one folder per symptom.** Each folder runs against an official release binary (checked by SHA-256), shows the real output next to the expected one, and says what a fixed build changes. Most need no cluster.

## Layout

| Folder | Holds |
|---|---|
| [`open/`](open/) | Bugs not fixed in a released mirrord yet |
| [`resolved/`](resolved/) | Bugs whose fix shipped in a release |

**A repro moves from `open/` to `resolved/` once its fix ships in a release.** The move keeps the folder name, and its README gains the fixing PR and the first release that has it, with the fixed output next to the old one.

## Open

| Folder | Symptom | Platform | Needs a cluster? |
|---|---|---|---|
| [`windows-stderr-pipe-stall/`](open/windows-stderr-pipe-stall/) | With `MIRRORD_LOG` set, a child started with piped stderr stalls 30 s | Windows | no |
| [`windows-null-call-crash-record/`](open/windows-null-call-crash-record/) | A crash from calling a null pointer leaves a record with no stack; one way a dump comes out empty | Windows | no |
| [`windows-version-info-globalroot/`](open/windows-version-info-globalroot/) | Reading a DLL's version info from another process through its NT path (a fix's mechanism) | Windows | no |
| [`windows-secrets-path-read-locally/`](open/windows-secrets-path-read-locally/) | The pod's service-account token is read from the laptop | Windows | Part 1 no, Part 2 yes |
| [`windows-hostname-repeated-remote-reads/`](open/windows-hostname-repeated-remote-reads/) | Every `gethostname()` reads the pod's hostname again | Windows | yes |
| [`windows-layer-extraction-long-path/`](open/windows-layer-extraction-long-path/) | The CLI can't write its layer when the layer's path is over 260 characters (`main` only) | Windows | no |
| [`windows-mirrord-dump-unsupported/`](open/windows-mirrord-dump-unsupported/) | `mirrord dump` refuses to run | Windows | no |
| [`kube-exec-helper-runs/`](open/kube-exec-helper-runs/) | One mirrord session runs the kubeconfig's credential helper 9-12 times | any (run on Windows) | no (fake API server) |
| [`kube-rs-exec-helper-runs-per-client/`](open/kube-rs-exec-helper-runs-per-client/) | kube-rs runs the credential helper 3 times per client build | any | no |
| [`kube-rs-exec-interactive-without-terminal/`](open/kube-rs-exec-interactive-without-terminal/) | kube-rs tells the credential helper it may prompt with no terminal | any | no |

## Resolved

None yet.

## Conventions

- **Seen** means observed in a run; **read** means checked in source; **inferred** means neither.
- **Runs never take focus.** Windows runners start processes on an inactive desktop, inside a kill-on-close job.
- **Output folders are git-ignored**; they hold local paths.
- **Diagrams** are Excalidraw: the `.excalidraw` source sits next to its light and dark PNGs.
