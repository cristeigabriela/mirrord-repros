"""A stand-in for `kubelogin get-token --login devicecode`, run as a kubeconfig exec credential helper.

Each run appends one JSON line to the log: when it ran, which process ran it, and what it could
see of its console. It then prints a device-code style prompt to stderr, as kubelogin does, waits
`delay` seconds (the time one real `kubelogin` -> `az` run can take), and prints an
ExecCredential whose token lasts one hour.

Usage: python fake_kubelogin.py <log path> <delay seconds>
"""

import ctypes
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOKEN_LIFETIME = timedelta(hours=1)

# GetFileType results, from the Windows SDK (winbase.h). Python's stdlib has no named constants.
FILE_TYPES = {0x0000: "unknown", 0x0001: "disk", 0x0002: "char", 0x0003: "pipe"}
# STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE, from the Windows SDK (processenv.h).
STD_HANDLES = {"stdin": -10, "stdout": -11, "stderr": -12}

# Environment variables that tell which mirrord process ran the helper.
ROLE_MARKERS = (
    "MIRRORD_AGENT_CONNECT_INFO",  # set only on the internal proxy
    "MIRRORD_UP_SERVICE",  # set on each `mirrord up` service's `mirrord exec`
)


def handle_types():
    """Says whether stdin/stdout/stderr are a console, a pipe, the null device or a file."""
    if os.name != "nt":
        return {}
    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    kernel32.GetFileType.argtypes = [ctypes.c_void_p]
    kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    types = {}
    for name, number in STD_HANDLES.items():
        handle = kernel32.GetStdHandle(number)
        if not handle:
            types[name] = "none"
            continue
        kind = FILE_TYPES.get(kernel32.GetFileType(handle), "unknown")
        # The null device is a "char" file too; only a console answers GetConsoleMode.
        if kind == "char":
            kind = "console" if kernel32.GetConsoleMode(handle, ctypes.byref(ctypes.c_uint32())) else "null device"
        types[name] = kind
    return types


def main():
    log_path = Path(sys.argv[1])
    delay = float(sys.argv[2])
    started = time.time()
    exec_info = json.loads(os.environ.get("KUBERNETES_EXEC_INFO", "{}"))

    # kubelogin's device-code flow prints this to stderr, then polls the token endpoint.
    print("To sign in, use a web browser to open the page https://127.0.0.1:3000/device.", file=sys.stderr, flush=True)
    time.sleep(delay)

    expiration = datetime.now(timezone.utc) + TOKEN_LIFETIME
    credential = {
        # Answer in the version kube asked for, as kubelogin does.
        "apiVersion": exec_info.get("apiVersion", "client.authentication.k8s.io/v1beta1"),
        "kind": "ExecCredential",
        "status": {"token": "fake-token", "expirationTimestamp": expiration.strftime("%Y-%m-%dT%H:%M:%SZ")},
    }
    record = {
        "start": started,
        "end": time.time(),
        "pid": os.getpid(),
        "ppid": os.getppid(),
        "markers": {key: key in os.environ for key in ROLE_MARKERS},
        "interactive": exec_info.get("spec", {}).get("interactive"),
        "handles": handle_types(),
    }
    with log_path.open("a", encoding="utf-8") as stream:
        print(json.dumps(record), file=stream)
    print(json.dumps(credential))


if __name__ == "__main__":
    main()
