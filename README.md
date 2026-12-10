# mirrord repros

**Minimal, synthetic reproductions of mirrord bugs, one folder per symptom.** Each folder runs against an official release binary (checked by SHA-256), shows the real output next to the expected one, and says what a fixed build changes. Most need no cluster.

## Folders

| Folder | Symptom | Platform | Needs a cluster? |
|---|---|---|---|
| [`windows-stderr-pipe-stall/`](windows-stderr-pipe-stall/) | With `MIRRORD_LOG` set, a child started with piped stderr stalls 30 s | Windows | no |
| [`windows-null-call-crash-record/`](windows-null-call-crash-record/) | A crash from calling a null pointer leaves a record with no stack; one way a dump comes out empty | Windows | no |
| [`windows-version-info-globalroot/`](windows-version-info-globalroot/) | Reading a DLL's version info from another process through its NT path (a fix's mechanism) | Windows | no |
| [`windows-secrets-path-read-locally/`](windows-secrets-path-read-locally/) | The pod's service-account token is read from the laptop | Windows | Part 1 no, Part 2 yes |
| [`windows-hostname-repeated-remote-reads/`](windows-hostname-repeated-remote-reads/) | Every `gethostname()` reads the pod's hostname again | Windows | yes |
| [`windows-mirrord-dump-unsupported/`](windows-mirrord-dump-unsupported/) | `mirrord dump` refuses to run | Windows | no |
| [`kube-exec-helper-runs/`](kube-exec-helper-runs/) | One mirrord session runs the kubeconfig's credential helper 9-12 times | any (run on Windows) | no (fake API server) |
| [`kube-rs-exec-helper-runs-per-client/`](kube-rs-exec-helper-runs-per-client/) | kube-rs runs the credential helper 3 times per client build | any | no |
| [`kube-rs-exec-interactive-without-terminal/`](kube-rs-exec-interactive-without-terminal/) | kube-rs tells the credential helper it may prompt with no terminal | any | no |

## Conventions

- **Seen** means observed in a run; **read** means checked in source; **inferred** means neither.
- **Runs never take focus.** Windows runners start processes on an inactive desktop, inside a kill-on-close job.
- **Output folders are git-ignored**; they hold local paths.
- **Diagrams** are Excalidraw: the `.excalidraw` source sits next to its light and dark PNGs.
