//! Counts how many times building one `kube::Client` runs the kubeconfig's exec credential helper.
//!
//! The program is its own helper: the kubeconfig it writes points `users[].user.exec` back at
//! this executable with the `exec-helper` argument. Each helper run appends one line to a log,
//! sleeps a little (as a real helper such as `kubelogin` or `aws eks get-token` takes time),
//! and prints a token.
//!
//! Usage: `cargo run [-- <helper sleep ms>]`, or `cargo run --no-default-features` for a build
//! without a TLS stack.

use std::{
    fs::OpenOptions,
    io::Write,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

use kube::config::{KubeConfigOptions, Kubeconfig};

const HELPER_ARG: &str = "exec-helper";
const DEFAULT_HELPER_SLEEP_MS: u64 = 500;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).map(String::as_str) == Some(HELPER_ARG) {
        let log = PathBuf::from(&args[2]);
        let sleep_ms = args[3].parse().expect("the sleep is a number of milliseconds");
        return run_as_helper(&log, sleep_ms);
    }
    let sleep_ms = args
        .get(1)
        .map_or(DEFAULT_HELPER_SLEEP_MS, |ms| ms.parse().expect("the sleep is a number of milliseconds"));
    tokio::runtime::Runtime::new()
        .expect("a tokio runtime")
        .block_on(build_one_client(sleep_ms));
}

/// What kube runs as the credential helper.
fn run_as_helper(log: &Path, sleep_ms: u64) {
    let mut log = OpenOptions::new().create(true).append(true).open(log).expect("the run log opens");
    writeln!(log, "helper run, pid {}", std::process::id()).expect("the run log is writable");
    std::thread::sleep(Duration::from_millis(sleep_ms));
    // An expiry makes kube treat the token as refreshable, as with `kubelogin`, which always
    // sends one. Without it the count is the same.
    let credential = serde_json::json!({
        "apiVersion": "client.authentication.k8s.io/v1",
        "kind": "ExecCredential",
        "status": { "token": "not-a-real-token", "expirationTimestamp": "2099-01-01T00:00:00Z" },
    });
    println!("{credential}");
}

async fn build_one_client(sleep_ms: u64) {
    let dir = std::env::temp_dir().join(format!("kube-exec-helper-runs-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("the temp folder is writable");
    let log = dir.join("helper-runs.log");
    let kubeconfig_path = dir.join("kubeconfig.json");
    let me = std::env::current_exe().expect("own exe path");

    // JSON is valid kubeconfig YAML, and it needs no escaping for Windows paths.
    let kubeconfig = serde_json::json!({
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": "repro",
        "contexts": [{ "name": "repro", "context": { "cluster": "repro", "user": "repro" } }],
        // Nothing listens here and nothing connects: building a client sends no request.
        // `http` so the build without a TLS stack doesn't stop at "TLS required".
        "clusters": [{ "name": "repro", "cluster": { "server": "http://127.0.0.1:1" } }],
        "users": [{ "name": "repro", "user": { "exec": {
            "apiVersion": "client.authentication.k8s.io/v1",
            "command": me,
            "args": [HELPER_ARG, log, sleep_ms.to_string()],
            // The count is the same for every mode; `Never` keeps the helper off the terminal.
            "interactiveMode": "Never",
        } } }],
    });
    std::fs::write(&kubeconfig_path, kubeconfig.to_string()).expect("the kubeconfig is writable");

    let kubeconfig = Kubeconfig::read_from(&kubeconfig_path).expect("the kubeconfig parses");
    let config = kube::Config::from_custom_kubeconfig(kubeconfig, &KubeConfigOptions::default())
        .await
        .expect("the kubeconfig loads");

    let started = Instant::now();
    let built = kube::Client::try_from(config);
    let elapsed = started.elapsed();

    let runs = std::fs::read_to_string(&log).map_or(0, |text| text.lines().count());
    let tls = if cfg!(feature = "rustls-tls") { "rustls-tls" } else { "none" };
    println!("kube 5.3.0, TLS stack: {tls}, helper sleeps {sleep_ms} ms per run");
    match built {
        Ok(_) => println!("built one kube::Client in {:.2} s", elapsed.as_secs_f64()),
        Err(error) => println!("client build failed after {:.2} s: {error}", elapsed.as_secs_f64()),
    }
    println!("exec helper runs: {runs}");

    std::fs::remove_dir_all(&dir).expect("the temp folder is removable");
}
