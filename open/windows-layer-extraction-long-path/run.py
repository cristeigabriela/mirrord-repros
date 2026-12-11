# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = ["pywin32==312"]
# ///
"""Runs mirrord with a long temporary directory, on an inactive desktop, with no cluster.

Each case gets a short folder under cases/, and TEMP/TMP point at a folder nested in it that is
exactly --length characters long: short enough that Windows still uses it (it ignores a TEMP over
260), long enough that the layer's path in it passes 260. `mirrord exec` runs in trace-only mode
against an unused intproxy address, so the CLI writes the layer, injects it and runs the program
without Kubernetes.

Cases:
  exec      `mirrord exec`: the layer goes to <TEMP>\\mirrord, then the program runs.
  fallback  as `exec`, but <TEMP>\\mirrord is a file, so the layer goes to <TEMP>\\mirrord-<id>.
  extract   `mirrord extract <folder>`, with a folder of --dest-length characters.
"""

import argparse
from contextlib import ExitStack
import json
import os
from os import environ
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic, sleep
from uuid import uuid4

import win32con
import win32event
import win32file
import win32job
import win32process
import win32service
from pywintypes import SECURITY_ATTRIBUTES


SCRIPT_DIR = Path(__file__).resolve().parent
CASES_DIR = SCRIPT_DIR / "cases"
ROOT_TIMEOUT_MS = 60_000
JOB_DEADLINE_SECONDS = 5
JOB_POLL_INTERVAL_SECONDS = 0.05
NO_PROXY_ADDRESS = "127.0.0.1:1"
LONG_SEGMENT = "a-folder-that-makes-the-path-long"
CASES = ("exec", "fallback", "extract")


def verbatim(path: Path) -> str:
    """Python's own calls need the `\\\\?\\` prefix past 260 characters on some machines."""
    return "\\\\?\\" + str(path)


def long_folder(base: Path, length: int) -> Path:
    """Creates a folder in `base` whose path is exactly `length` characters long."""
    folder = base
    while length - len(str(folder)) > len(LONG_SEGMENT) + 3:
        folder = folder / LONG_SEGMENT
    folder = folder / ("t" * (length - len(str(folder)) - 1))
    assert len(str(folder)) == length, (len(str(folder)), length)
    os.makedirs(verbatim(folder))
    return folder


def launch_on_inactive_desktop(command, environment, console_log, cwd):
    desktop_name = f"long-layer-path-{uuid4()}"
    no_flags = 0
    default_security = None
    desktop = win32service.CreateDesktop(
        desktop_name, no_flags, win32con.DESKTOP_CREATEWINDOW, default_security,
    )
    with ExitStack() as cleanup:
        cleanup.callback(desktop.CloseDesktop)
        job = win32job.CreateJobObject(default_security, desktop_name)
        cleanup.callback(job.Close)
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)

        inheritable = SECURITY_ATTRIBUTES()
        inheritable.bInheritHandle = True
        no_template = None
        output = win32file.CreateFile(
            str(console_log), win32con.GENERIC_WRITE,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE, inheritable,
            win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, no_template,
        )
        cleanup.callback(output.Close)
        stdin = win32file.CreateFile(
            "NUL", win32con.GENERIC_READ, win32con.FILE_SHARE_READ, inheritable,
            win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, no_template,
        )
        cleanup.callback(stdin.Close)
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = desktop_name
        startup.dwFlags = win32con.STARTF_USESTDHANDLES
        startup.hStdInput = stdin
        startup.hStdOutput = output
        startup.hStdError = output

        # Resume only once the job owns the whole future process tree.
        flags = win32con.CREATE_SUSPENDED | win32con.CREATE_NO_WINDOW
        inherit_stdio = True
        process, thread, _, _ = win32process.CreateProcess(
            str(command[0]), subprocess.list2cmdline([str(arg) for arg in command]),
            default_security, default_security, inherit_stdio, flags, environment, str(cwd), startup,
        )
        cleanup.callback(process.Close)
        cleanup.callback(thread.Close)
        win32job.AssignProcessToJobObject(job, process)
        win32process.ResumeThread(thread)
        if win32event.WaitForSingleObject(process, ROOT_TIMEOUT_MS) != win32event.WAIT_OBJECT_0:
            return "timed out"
        exit_code = win32process.GetExitCodeProcess(process)
        deadline = monotonic() + JOB_DEADLINE_SECONDS
        while monotonic() < deadline:
            counts = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)
            if not counts["ActiveProcesses"]:
                break
            sleep(JOB_POLL_INTERVAL_SECONDS)
        return exit_code


def listing(folder: Path) -> list[str]:
    entries = []
    for entry in sorted(os.listdir(verbatim(folder))):
        full = Path(folder, entry)
        if os.path.isdir(verbatim(full)):
            inner = sorted(os.listdir(verbatim(full)))
            entries.append(f"{entry}\\  ({len(inner)} entries) {inner}")
        else:
            entries.append(f"{entry}  ({os.path.getsize(verbatim(full))} bytes)")
    return entries


def run_case(label, binary, case, length, dest_length):
    case_dir = Path(mkdtemp(prefix=f"{label}-{case}-", dir=CASES_DIR))
    layer_logs = case_dir / "layer-logs"
    layer_logs.mkdir()
    config = case_dir / "config.json"
    config.write_text(json.dumps({"operator": False, "telemetry": False}), encoding="utf-8")
    console = case_dir / "console.txt"
    temp = long_folder(case_dir / "temp", length)

    if case == "extract":
        destination = long_folder(case_dir / "dest", dest_length)
        command = [binary, "extract", destination]
        watched = destination
    else:
        if case == "fallback":
            with open(verbatim(temp / "mirrord"), "w", encoding="utf-8") as occupied:
                occupied.write("a file where the layer's folder would go")
        program = [Path(sys._base_executable), "-c", "print('the program ran')"]
        command = [binary, "exec", "-f", config, "--", *program]
        watched = temp

    # Windows necessities only: no product settings, tokens or proxies from this session.
    os_keys = ("SYSTEMROOT", "WINDIR", "PATH", "USERPROFILE", "LOCALAPPDATA", "COMSPEC")
    env = {key: environ[key] for key in os_keys if key in environ}
    env.update({
        "TEMP": str(temp),
        "TMP": str(temp),
        "KUBECONFIG": str(case_dir / "no-kubeconfig"),
        "MIRRORD_TEST_INTPROXY_ADDR": NO_PROXY_ADDRESS,
        "MIRRORD_LAYER_TRACE_ONLY": "true",
        "MIRRORD_CHECK_VERSION": "false",
        "MIRRORD_PROGRESS_MODE": "simple",
        "MIRRORD_LAYER_LOG_PATH": str(layer_logs),
    })

    print(f"=== {label} {case}: {case_dir.name}")
    print(f"TEMP is {len(str(temp))} characters")
    exit_code = launch_on_inactive_desktop([binary.resolve()] + command[1:], env, console, case_dir)
    print(f"mirrord exit code: {exit_code}")
    print("console:")
    for line in console.read_text(encoding="utf-8", errors="replace").splitlines():
        print(f"  {line}")
    print(f"{watched.relative_to(case_dir)} holds:")
    for entry in listing(watched):
        print(f"  {entry}")
    print(f"layer logs written: {len(os.listdir(layer_logs))}")
    print()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--label", required=True, help="names the case folders, e.g. before or after")
    parser.add_argument("--length", type=int, default=250, help="TEMP's exact length")
    parser.add_argument("--dest-length", type=int, default=280, help="the extract folder's length")
    parser.add_argument("--case", choices=CASES, action="append", help="one case; repeatable")
    parser.add_argument("binary", type=Path, help="the mirrord.exe to run")
    args = parser.parse_args()
    CASES_DIR.mkdir(exist_ok=True)
    for case in args.case or CASES:
        run_case(args.label, args.binary, case, args.length, args.dest_length)


if __name__ == "__main__":
    main()
