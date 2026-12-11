# /// script
# requires-python = ">=3.11"
# dependencies = ["cryptography>=44"]
# ///
"""Count kubeconfig exec credential helper runs per mirrord process, with no cluster.

A fake Kubernetes API server (and, for the `-operator` scenarios, a fake mirrord operator) runs on
127.0.0.1. The kubeconfig's exec helper is `fake_kubelogin.py`, which logs every run with the
process that ran it and sleeps `--delay` seconds, like a real `kubelogin` -> `az` run.

Usage: uv run kube_helper_runs.py <path to mirrord.exe> <scenario> [--delay SECONDS] [--out DIR]
                                  [--share-kube-credentials]
Scenarios: exec-oss, exec-operator, intproxy, up-oss, up-operator.

`--share-kube-credentials` turns on mirrord's `experimental.share_kube_credentials`. In the
`intproxy` scenario it also starts the run the proxy belongs to: a `mirrord exec`, as in
`exec-operator`, and hands the proxy that run's credential file, as `mirrord exec` does.
"""

import glob

import argparse
import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha1
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import ssl
from socketserver import ThreadingMixIn
import subprocess
import sys
import time
from threading import Lock, Thread

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

LOOPBACK = "127.0.0.1"
CONTEXT = "kube-helper-runs"
HERE = Path(__file__).resolve().parent
HELPER = HERE / "fake_kubelogin.py"
EXEC_VERSION = "client.authentication.k8s.io/v1beta1"
WS_PROTOCOL = "v4.channel.k8s.io"
WS_ACCEPT_SUFFIX = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455 section 4.2.2
OPERATOR_PATH = "/apis/operator.metalbear.co/v1/mirrordoperators/operator"
RUN_TIMEOUT_SECONDS = 90
SESSION_ID = 1
PROMPT = "To sign in"

# The operator status object the CLI reads first. Only what the operator check, the license check
# and the client certificate request read. An old operator version, so the CLI asks for nothing
# newer.
OPERATOR = {
    "apiVersion": "operator.metalbear.co/v1",
    "kind": "MirrordOperator",
    "metadata": {"name": "operator"},
    "spec": {
        "operator_version": "3.232.0",
        "default_namespace": "default",
        "supported_features": ["ProxyApi"],
        "license": {
            "name": "fake",
            "organization": "fake",
            "expire_at": "2099-01-01",
            "fingerprint": "ZmFrZS1maW5nZXJwcmludA",
            "subscription_id": None,
        },
        "protocol_version": "1.20.0",
    },
}


def not_found(path):
    return {"kind": "Status", "apiVersion": "v1", "status": "Failure", "message": f"{path} not found",
            "reason": "NotFound", "code": 404}


@dataclass
class Scenario:
    name: str
    operator: bool
    command: str  # "exec", "up" or "intproxy"


SCENARIOS = {
    "exec-oss": Scenario("exec-oss", operator=False, command="exec"),
    "exec-operator": Scenario("exec-operator", operator=True, command="exec"),
    "intproxy": Scenario("intproxy", operator=True, command="intproxy"),
    "up-oss": Scenario("up-oss", operator=False, command="up"),
    "up-operator": Scenario("up-operator", operator=True, command="up"),
}


class ThreadingServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


@dataclass
class ServerState:
    scenario: Scenario
    started: float
    requests: list = field(default_factory=list)
    lock: Lock = field(default_factory=Lock)


class FakeApi(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def record(self, status):
        state = self.server.state
        with state.lock:
            state.requests.append({
                "t": round(time.time() - state.started, 3),
                "method": self.command,
                "path": self.path,
                "status": status,
                "auth": "Bearer" if self.headers.get("Authorization", "").startswith("Bearer ") else None,
                # The header mirrord adds once it has the operator's client certificate.
                "client_der": bool(self.headers.get("X-Client-Der")),
            })

    def reply_json(self, status, body):
        data = json.dumps(body).encode()
        self.record(status)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self):
        state = self.server.state
        path = self.path.split("?")[0]
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self.upgrade()
        if path == "/version":
            return self.reply_json(200, {"major": "1", "minor": "30", "gitVersion": "v1.30.0", "platform": "linux/amd64"})
        if path == OPERATOR_PATH and state.scenario.operator:
            return self.reply_json(200, OPERATOR)
        return self.reply_json(404, not_found(path))

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self.read_body()
        if path == f"{OPERATOR_PATH}/certificate" and self.server.state.scenario.operator:
            return self.reply_json(200, certificate_for(body))
        return self.reply_json(404, not_found(path))

    do_PUT = do_PATCH = do_DELETE = do_POST

    def upgrade(self):
        """Accepts the operator's target websocket and holds it until the client goes away.

        It never speaks mirrord's protocol, so `exec` and `up` give up 30 s later. By then every
        helper run before the internal proxy has happened.
        """
        key = self.headers["Sec-WebSocket-Key"] + WS_ACCEPT_SUFFIX
        accept = base64.b64encode(sha1(key.encode("ascii")).digest()).decode("ascii")
        self.record(101)
        self.send_response_only(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Connection", "Upgrade")
        self.send_header("Upgrade", "websocket")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.send_header("Sec-WebSocket-Protocol", WS_PROTOCOL)
        self.end_headers()
        self.connection.settimeout(RUN_TIMEOUT_SECONDS)
        try:
            while self.connection.recv(4096):
                pass
        except OSError:
            pass
        self.close_connection = True

    def log_message(self, *_):
        pass


def der(tag, content):
    length = len(content)
    if length < 0x80:
        encoded = bytes([length])
    else:
        size = (length.bit_length() + 7) // 8
        encoded = bytes([0x80 | size]) + length.to_bytes(size, "big")
    return bytes([tag]) + encoded + content


def der_items(data):
    """Splits concatenated DER TLVs into their full encodings."""
    items, at = [], 0
    while at < len(data):
        length, header = data[at + 1], 2
        if length & 0x80:
            size = length & 0x7F
            length, header = int.from_bytes(data[at + 2:at + 2 + size], "big"), 2 + size
        items.append(data[at:at + header + length])
        at += header + length
    return items


def der_content(item):
    length = item[1]
    return item[2 + (length & 0x7F if length & 0x80 else 0):]


SEQUENCE, SET, INTEGER, BIT_STRING, OID, UTF8, UTC_TIME = 0x30, 0x31, 0x02, 0x03, 0x06, 0x0C, 0x17
ED25519 = der(SEQUENCE, der(OID, bytes([0x2B, 0x65, 0x70])))  # 1.3.101.112
COMMON_NAME = bytes([0x55, 0x04, 0x03])  # 2.5.4.3


def certificate_for(csr_pem):
    """Answers the CLI's client certificate request, as the operator's `certificate` route does.

    The request carries an X25519 key, which no signing library puts in a certificate, so the
    certificate is assembled here around the request's own key. Its signature is zeros: the CLI
    only stores the certificate and sends it back, and the fake API never checks it.
    """
    body = "".join(line for line in csr_pem.decode("ascii").splitlines() if "-----" not in line)
    csr = base64.b64decode(body)
    request_info = der_items(der_content(csr))[0]
    # CertificationRequestInfo: version, subject, subjectPublicKeyInfo, attributes.
    _, subject, public_key, *_ = der_items(der_content(request_info))
    issuer = der(SEQUENCE, der(SET, der(SEQUENCE, der(OID, COMMON_NAME) + der(UTF8, b"fake operator"))))
    now = time.time()
    validity = der(SEQUENCE, b"".join(
        der(UTC_TIME, time.strftime("%y%m%d%H%M%SZ", time.gmtime(moment)).encode())
        for moment in (now - 3600, now + 86400)
    ))
    tbs = der(SEQUENCE, der(0xA0, der(INTEGER, b"\x02")) + der(INTEGER, b"\x01") + ED25519 + issuer
              + validity + subject + public_key)
    certificate = der(SEQUENCE, tbs + ED25519 + der(BIT_STRING, b"\x00" + bytes(64)))
    encoded = base64.b64encode(certificate).decode()
    lines = [encoded[i:i + 64] for i in range(0, len(encoded), 64)]
    return "-----BEGIN CERTIFICATE-----\n" + "\n".join(lines) + "\n-----END CERTIFICATE-----\n"


def make_tls(root):
    """A self-signed server certificate for 127.0.0.1, which the kubeconfig then trusts.

    No basicConstraints extension: rustls refuses a CA certificate used as a server's own.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CONTEXT)])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address(LOOPBACK))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = root / "certificate.pem"
    key_path = root / "key.pem"
    pem.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(pem, key_path)
    return tls, pem.read_text(encoding="ascii")


def minimal_env(work):
    # OS essentials only: not the caller's mirrord config, kubeconfig, cluster credentials or proxies.
    inherit = ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "LANG")
    env = {key: os.environ[key] for key in inherit if key in os.environ}
    # mirrord keeps state under the home folder; point it at the run folder.
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "XDG_CONFIG_HOME"):
        env[key] = str(work)
    env.update(MIRRORD_CHECK_VERSION="false", NO_PROXY=LOOPBACK, PYTHONUTF8="1")
    return env


def kubeconfig(port, certificate, helper_log, delay):
    cluster = {"server": f"https://{LOOPBACK}:{port}",
               "certificate-authority-data": base64.b64encode(certificate.encode()).decode()}
    auth = {
        "command": sys.executable,
        "args": [str(HELPER), str(helper_log), str(delay)],
        "apiVersion": EXEC_VERSION,
        # What `kubelogin convert-kubeconfig` writes for devicecode.
        "interactiveMode": "IfAvailable",
    }
    return {
        "apiVersion": "v1", "kind": "Config",
        "clusters": [{"name": CONTEXT, "cluster": cluster}],
        "users": [{"name": CONTEXT, "user": {"exec": auth}}],
        "contexts": [{"name": CONTEXT, "context": {"cluster": CONTEXT, "user": CONTEXT, "namespace": "default"}}],
        "current-context": CONTEXT,
    }


def role(record):
    # By environment, not by parent pid: under `uv run`, a venv's python.exe is a launcher that
    # starts the real interpreter as its own child, so the helper's parent isn't mirrord.
    if record["markers"]["MIRRORD_AGENT_CONNECT_INFO"]:
        return "internal proxy"
    if record["markers"]["MIRRORD_UP_SERVICE"]:
        return "up service's exec"
    return "CLI (the command run)"


def kill_tree(pid):
    # Only the tree of the process this script started, by its pid.
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def shared_credential_file(work, root, deadline):
    """The credential file the `mirrord exec` run `root` made under `work`, once it holds a token."""
    while time.time() < deadline and root.poll() is None:
        for path in glob.glob(str(work / ".mirrord" / "kube-credentials" / "*" / "credentials.json")):
            try:
                if json.loads(Path(path).read_text(encoding="utf-8")).get("credentials"):
                    return Path(path)
            except (OSError, ValueError):
                pass  # Mid-write; read it again.
        time.sleep(0.1)
    raise RuntimeError("the `mirrord exec` run never wrote its kube credential file")


def run(binary, scenario, delay, work, share):
    tls_dir = work / "tls"
    tls_dir.mkdir(parents=True)
    tls, certificate = make_tls(tls_dir)
    helper_log = work / "helper.jsonl"
    state = ServerState(scenario, time.time())
    with ThreadingServer((LOOPBACK, 0), FakeApi) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        server.state = state
        Thread(target=server.serve_forever, daemon=True).start()

        kube_path = work / "kubeconfig.json"
        kube_path.write_text(json.dumps(kubeconfig(server.server_port, certificate, helper_log, delay)), encoding="utf-8")
        config = {
            "kubeconfig": str(kube_path),
            "telemetry": False,
            # One attempt per request: retries would add requests, not helper runs, and slow the run.
            "startup_retry": {"max_retries": 0},
            "target": {"path": "targetless"},
            "internal_proxy": {"log_destination": str(work / "intproxy.log"), "log_level": "mirrord=debug"},
        }
        if scenario.operator:
            config["operator"] = True
        if share:
            config["experimental"] = {"share_kube_credentials": True}
        config_path = work / "mirrord.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        env = minimal_env(work)
        env["KUBECONFIG"] = str(kube_path)
        # Plain progress lines, so stdout and stderr read in order.
        env["MIRRORD_PROGRESS_MODE"] = "std"

        if scenario.command == "exec":
            argv = [binary, "exec", "-f", config_path, "--", "cmd.exe", "/c", "echo", "app ran"]
        elif scenario.command == "up":
            up_path = work / "mirrord-up.yaml"
            operator_line = "  operator: true\n" if scenario.operator else ""
            # `common` takes only a few settings; the rest go in each service's `config_patch`.
            share_line = "      experimental:\n        share_kube_credentials: true\n" if share else ""
            up_path.write_text(
                "common:\n  telemetry: false\n" + operator_line
                + "services:\n  svc:\n    target: none\n    config_patch:\n      startup_retry:\n        max_retries: 0\n" + share_line
                + "    run:\n      command: [\"cmd.exe\", \"/c\", \"echo\", \"app ran\"]\n",
                encoding="utf-8",
            )
            argv = [binary, "up", "-f", up_path, "--no-ui"]
        else:
            # The internal proxy alone, with the environment `mirrord exec` gives it. The fake
            # operator above can't take `exec` far enough to start one.
            argv = [binary, "intproxy"]
            if share:
                # The run the proxy belongs to. Its own output goes to files: nothing reads it live.
                root = subprocess.Popen(
                    [binary, "exec", "-f", config_path, "--", "cmd.exe", "/c", "echo", "app ran"],
                    cwd=work, env=env, stdin=subprocess.DEVNULL,
                    stdout=(work / "root-stdout.txt").open("w"), stderr=(work / "root-stderr.txt").open("w"),
                )
                credential_file = shared_credential_file(work, root, time.time() + RUN_TIMEOUT_SECONDS)
                argv += ["--kube-credentials", str(credential_file)]
            env["MIRRORD_RESOLVED_CONFIG"] = resolved_config(binary, config_path, env)
            env["MIRRORD_AGENT_CONNECT_INFO"] = json.dumps({"Operator": {
                "id": SESSION_ID, "connect_url": "/intproxy-only", "client_cert": certificate,
                "operator_version": "3.232.0", "allow_reconnect": False,
            }})

        started = time.time()
        process = subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   encoding="utf-8", errors="replace")
        # A proxy that shares its run's credential has its client within seconds; it then waits on
        # the fake operator, like the proxy alone, so it's stopped once its run ends.
        limit = 20 if share and scenario.command == "intproxy" else RUN_TIMEOUT_SECONDS
        try:
            stdout, stderr = process.communicate(timeout=limit)
            outcome = f"exit {process.returncode}"
        except subprocess.TimeoutExpired:
            kill_tree(process.pid)
            stdout, stderr = process.communicate()
            outcome = f"stopped (still running at the {limit} s limit)"
        elapsed = time.time() - started
        if share and scenario.command == "intproxy":
            kill_tree(root.pid)
            root.wait()
        server.shutdown()

    helpers = [json.loads(line) for line in helper_log.read_text(encoding="utf-8").splitlines()] if helper_log.exists() else []
    report = {
        "scenario": scenario.name,
        "binary": str(binary),
        "outcome": outcome,
        "elapsed_s": round(elapsed, 2),
        "prompt_lines": {"stdout": stdout.count(PROMPT), "stderr": stderr.count(PROMPT)},
        "helper_runs": [
            {"role": role(h), "pid": h["pid"],
             "start_s": round(h["start"] - started, 3), "seconds": round(h["end"] - h["start"], 3),
             "interactive": h["interactive"], "handles": h["handles"]}
            for h in helpers
        ],
        "requests": [dict(r, t=round(r["t"] - (started - state.started), 3)) for r in state.requests],
    }
    (work / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (work / "cli-stdout.txt").write_text(stdout, encoding="utf-8")
    (work / "cli-stderr.txt").write_text(stderr, encoding="utf-8")
    return report


def resolved_config(binary, config_path, env):
    verify = subprocess.run([binary, "verify-config", "--resolved", config_path], cwd=config_path.parent,
                            env=env, capture_output=True, text=True, check=True, timeout=60)
    config = json.loads(verify.stdout)["resolved_config"]
    # `verify-config` prints the key flattened; the internal proxy reads the tagged form.
    config["key"] = {"Provided": config["key"]}
    return base64.b64encode(json.dumps(config).encode()).decode()


def summary(report):
    lines = [f"== {report['scenario']}: {report['outcome']} after {report['elapsed_s']} s"]
    totals = {}
    for call in report["helper_runs"]:
        count, seconds = totals.get(call["role"], (0, 0.0))
        totals[call["role"]] = (count + 1, seconds + call["seconds"])
    for name, (count, seconds) in totals.items():
        lines.append(f"   {name}: {count} helper runs, {seconds:.2f} s in them")
    lines.append(f"   total: {len(report['helper_runs'])} helper runs")
    prompts = report["prompt_lines"]
    lines.append(f"   sign-in prompt lines the CLI printed: stdout {prompts['stdout']}, stderr {prompts['stderr']}")
    for call in report["helper_runs"]:
        lines.append(f"   helper @{call['start_s']:>7.2f}s pid={call['pid']} {call['role']}"
                     f" interactive={call['interactive']} handles={call['handles']}")
    for request in report["requests"]:
        # The path only: `up`'s query strings run to pages of filters. report.json has them whole.
        path = request["path"].split("?")[0]
        lines.append(f"   api    @{request['t']:>7.2f}s {request['method']} {path} -> {request['status']}"
                     f" auth={request['auth']} cert={request['client_der']}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("binary", type=Path)
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--delay", type=float, default=2.0, help="seconds each helper run takes (default 2)")
    parser.add_argument("--out", type=Path, default=HERE / "runs", help="where run folders go (default ./runs)")
    parser.add_argument("--share-kube-credentials", action="store_true",
                        help="turn on mirrord's experimental.share_kube_credentials")
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    suffix = "-shared" if args.share_kube_credentials else ""
    work = args.out.resolve() / f"{args.scenario}{suffix}-{time.strftime('%Y%m%d-%H%M%S')}"
    report = run(binary, SCENARIOS[args.scenario], args.delay, work, args.share_kube_credentials)
    print(summary(report))
    print(f"   details: {work}")


if __name__ == "__main__":
    main()
