//! Shows what kube tells an exec credential helper about interactivity when there is no
//! terminal: `spec.interactive` in `KUBERNETES_EXEC_INFO`.
//!
//! The program plays three roles:
//! * no arguments: for each `interactiveMode`, runs itself as `build <mode>` with stdin set to
//!   the null device, so the client is built by a process that has no terminal, then prints
//!   what the helper saw;
//! * `build <mode>`: builds one `kube::Client` from a kubeconfig whose exec helper is this
//!   program, and prints the helper's first record;
//! * `exec-helper <log>`: the helper itself. It records what kube told it, and prints a token.
//!
//! Run `cargo run` for the table, or `cargo run -- build IfAvailable` from a terminal to see the
//! same check with a terminal stdin.

use std::{
    io::{IsTerminal, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

use kube::config::{KubeConfigOptions, Kubeconfig};

const HELPER_ARG: &str = "exec-helper";
const BUILD_ARG: &str = "build";
/// `unset` means no `interactiveMode` line; client-go then defaults `v1beta1` to `IfAvailable`.
const MODES: [&str; 4] = ["unset", "IfAvailable", "Always", "Never"];

fn main() {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some(HELPER_ARG) => run_as_helper(Path::new(&args[2])),
        Some(BUILD_ARG) => tokio::runtime::Runtime::new()
            .expect("a tokio runtime")
            .block_on(build_one_client(&args[2])),
        _ => run_every_mode_without_terminal(),
    }
}

fn run_every_mode_without_terminal() {
    let me = std::env::current_exe().expect("own exe path");
    println!("mode         builder stdin is a terminal  helper stdin is a terminal  spec.interactive sent");
    for mode in MODES {
        let out = Command::new(&me)
            .args([BUILD_ARG, mode])
            // The point of the repro: the process that builds the client has no terminal.
            .stdin(Stdio::null())
            .output()
            .expect("the build child runs");
        let record: serde_json::Value = serde_json::from_slice(&out.stdout)
            .unwrap_or_else(|_| panic!("build {mode} printed: {}", String::from_utf8_lossy(&out.stdout)));
        // `Value` ignores width flags, so each cell becomes a `String` first.
        let cell = |key: &str| record[key].to_string();
        println!(
            "{mode:<12} {:<28} {:<27} {}",
            cell("builder_stdin_is_terminal"),
            cell("helper_stdin_is_terminal"),
            cell("interactive"),
        );
    }
}

/// What kube runs as the credential helper.
fn run_as_helper(log: &Path) {
    let exec_info = std::env::var("KUBERNETES_EXEC_INFO").unwrap_or_default();
    let exec_info: serde_json::Value = serde_json::from_str(&exec_info).unwrap_or_default();
    let record = serde_json::json!({
        "interactive": exec_info["spec"]["interactive"],
        "helper_stdin_is_terminal": std::io::stdin().is_terminal(),
    });
    let mut log = std::fs::OpenOptions::new().create(true).append(true).open(log).expect("the log opens");
    writeln!(log, "{record}").expect("the log is writable");
    // Answer in the apiVersion kube asked for, as real helpers do.
    let credential = serde_json::json!({
        "apiVersion": exec_info["apiVersion"],
        "kind": "ExecCredential",
        "status": { "token": "not-a-real-token" },
    });
    println!("{credential}");
}

async fn build_one_client(mode: &str) {
    let dir = std::env::temp_dir().join(format!("kube-exec-interactive-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("the temp folder is writable");
    let log = dir.join("helper.log");
    let kubeconfig_path = write_kubeconfig(&dir, &log, mode);

    let kubeconfig = Kubeconfig::read_from(&kubeconfig_path).expect("the kubeconfig parses");
    let config = kube::Config::from_custom_kubeconfig(kubeconfig, &KubeConfigOptions::default())
        .await
        .expect("the kubeconfig loads");
    // Building the client runs the helper; nothing is sent to the (absent) server.
    let built = kube::Client::try_from(config);

    let first_run = std::fs::read_to_string(&log)
        .ok()
        .and_then(|text| text.lines().next().map(str::to_owned))
        .and_then(|line| serde_json::from_str::<serde_json::Value>(&line).ok());
    let record = serde_json::json!({
        "builder_stdin_is_terminal": std::io::stdin().is_terminal(),
        "helper_stdin_is_terminal": first_run.as_ref().map(|r| r["helper_stdin_is_terminal"].clone()),
        "interactive": match (&first_run, &built) {
            (Some(run), _) => run["interactive"].clone(),
            (None, Err(error)) => format!("helper not run: {error}").into(),
            (None, Ok(_)) => "helper not run".into(),
        },
    });
    println!("{record}");
    std::fs::remove_dir_all(&dir).expect("the temp folder is removable");
}

fn write_kubeconfig(dir: &Path, log: &Path, mode: &str) -> PathBuf {
    let me = std::env::current_exe().expect("own exe path");
    let mut exec = serde_json::json!({
        // client-go only defaults a missing mode for `v1beta1`, so `unset` uses it.
        "apiVersion": if mode == "unset" { "client.authentication.k8s.io/v1beta1" } else { "client.authentication.k8s.io/v1" },
        "command": me,
        "args": [HELPER_ARG, log],
    });
    if mode != "unset" {
        exec["interactiveMode"] = mode.into();
    }
    // JSON is valid kubeconfig YAML, and it needs no escaping for Windows paths.
    let kubeconfig = serde_json::json!({
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": "repro",
        "contexts": [{ "name": "repro", "context": { "cluster": "repro", "user": "repro" } }],
        // Nothing listens here and nothing connects: building a client sends no request.
        "clusters": [{ "name": "repro", "cluster": { "server": "http://127.0.0.1:1" } }],
        "users": [{ "name": "repro", "user": { "exec": exec } }],
    });
    let path = dir.join("kubeconfig.json");
    std::fs::write(&path, kubeconfig.to_string()).expect("the kubeconfig is writable");
    path
}
