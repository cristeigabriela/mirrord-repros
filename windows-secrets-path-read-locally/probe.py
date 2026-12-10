"""Runs under mirrord: reads the workload identity token the way an Azure SDK would."""

import os
import sys

token_file = os.environ.get("AZURE_FEDERATED_TOKEN_FILE")
print(f"probe: python {sys.version.split()[0]}, cwd {os.getcwd()}", flush=True)
print(f"probe: AZURE_FEDERATED_TOKEN_FILE set: {token_file is not None} ({token_file!r})", flush=True)
if token_file is not None:
    try:
        with open(token_file, encoding="utf-8") as token:
            print(f"probe: read ok, first 20 chars: {token.read()[:20]}", flush=True)
    except OSError as error:
        print(f"probe: read failed: {error!r}", flush=True)

# Controls that tell the fs mode apart: both exist in the pod and not on this machine. Neither is in
# any Windows default list, so under `localwithoverrides` they should open locally and fail.
for control in ("/etc/passwd", "/etc/hostname"):
    try:
        with open(control, encoding="utf-8") as file:
            print(f"probe: control {control}: read ok, first 20 chars: {file.read()[:20]!r}", flush=True)
    except OSError as error:
        print(f"probe: control {control}: read failed: {error!r}", flush=True)
