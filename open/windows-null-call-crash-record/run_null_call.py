# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = ["pywin32==312"]
# ///
"""Run a mirrord Windows release against a native crasher, on an inactive desktop, with no cluster.

Each case runs `mirrord exec` on `crasher.exe` (or on `grandchild.py`, which starts it). The
crasher faults about a second in. mirrord's crash handler and crash monitor then write the crash
record, the minidump and the report into the case's folder.

Isolation: the CLI starts on a fresh, never-shown desktop, inside a kill-on-close job object, with
stdout and stderr going to `console.txt`. Nothing appears on the user's screen, and closing the job
ends anything still alive (the crash monitor holds its dialog open for a while).
"""

import argparse
import json
import subprocess
import sys
from contextlib import ExitStack
from enum import IntEnum
from os import environ
from pathlib import Path
from tempfile import mkdtemp
from time import monotonic, sleep
from uuid import uuid4

import win32api
import win32con
import win32event
import win32file
import win32job
import win32process
import win32service
from pywintypes import SECURITY_ATTRIBUTES
from pywintypes import error as Win32Error

SCRIPT_DIR = Path(__file__).resolve().parent
GRANDCHILD = SCRIPT_DIR / "grandchild.py"
ROOT_TIMEOUT_MS = 30_000
MONITOR_TIMEOUT_SECONDS = 15
JOB_POLL_INTERVAL_SECONDS = 0.05
# A test-only setting: the CLI uses this as an existing internal proxy instead of starting one and
# an agent. Nothing listens here, so no cluster is ever reached.
NO_PROXY_ADDRESS = "127.0.0.1:1"
CASES = ("worker-null", "worker-write", "main-null")
SHAPES = ("child", "grandchild")


class ExitCode(IntEnum):
    SUCCESS = 0
    FAILURE = 1


class IsolatedLaunchError(Exception):
    def __init__(self, program, pid, reason):
        super().__init__(f"isolated {program.name} pid {pid}: {reason}")
        self.program = program
        self.pid = pid
        self.reason = reason


def wait_for_job(job):
    """Returns the number of processes still in the job at the deadline (0 when all exited)."""
    deadline = monotonic() + MONITOR_TIMEOUT_SECONDS
    active = 0
    while monotonic() < deadline:
        counts = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)
        active = counts["ActiveProcesses"]
        if not active:
            return 0
        sleep(JOB_POLL_INTERVAL_SECONDS)
    for pid in win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList):
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            image = win32process.GetModuleFileNameEx(handle, None)
            handle.Close()
        except Win32Error as error:
            image = f"<unreadable: {error.strerror}>"
        print(f"  still in job: pid={pid} {image}")
    return active


def launch_on_inactive_desktop(command, environment, console_log):
    executable = command[0]
    desktop_name = f"mirrord-nullcall-repro-{uuid4()}"
    no_desktop_flags = 0
    default_desktop_security = None
    desktop = win32service.CreateDesktop(
        desktop_name, no_desktop_flags, win32con.DESKTOP_CREATEWINDOW, default_desktop_security,
    )
    with ExitStack() as cleanup:
        cleanup.callback(desktop.CloseDesktop)
        default_job_security = None
        job = win32job.CreateJobObject(default_job_security, desktop_name)
        cleanup.callback(job.Close)
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)

        child_io = SECURITY_ATTRIBUTES()
        child_io.bInheritHandle = True
        no_template = None
        output = win32file.CreateFile(
            str(console_log), win32con.GENERIC_WRITE, win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
            child_io, win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, no_template,
        )
        cleanup.callback(output.Close)
        input_device = win32file.CreateFile(
            "NUL", win32con.GENERIC_READ, win32con.FILE_SHARE_READ, child_io,
            win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, no_template,
        )
        cleanup.callback(input_device.Close)
        startup = win32process.STARTUPINFO()
        # The desktop was never switched to, so any window (the crash dialog) stays invisible.
        startup.lpDesktop = desktop_name
        startup.dwFlags = win32con.STARTF_USESTDHANDLES
        startup.hStdInput = input_device
        startup.hStdOutput = output
        startup.hStdError = output

        # Only resume after the job owns the whole future child tree.
        creation_flags = win32con.CREATE_SUSPENDED | win32con.CREATE_NO_WINDOW
        inherit_stdio = True
        default_process_security = default_thread_security = None
        process, thread, pid, _ = win32process.CreateProcess(
            str(executable), subprocess.list2cmdline([str(arg) for arg in command]),
            default_process_security, default_thread_security, inherit_stdio, creation_flags,
            environment, str(console_log.parent), startup,
        )
        cleanup.callback(process.Close)
        cleanup.callback(thread.Close)
        try:
            win32job.AssignProcessToJobObject(job, process)
        except Win32Error:
            win32process.TerminateProcess(process, ExitCode.FAILURE)
            raise
        win32process.ResumeThread(thread)
        if win32event.WaitForSingleObject(process, ROOT_TIMEOUT_MS) != win32event.WAIT_OBJECT_0:
            raise IsolatedLaunchError(executable, pid, "root execution timed out")
        exit_code = win32process.GetExitCodeProcess(process)
        # The crash monitor outlives the CLI while its dialog is up; note it, then the job ends it.
        still_active = wait_for_job(job)
        return pid, exit_code, still_active


def run_case(binary, crasher, out_dir, case, shape):
    case_dir = Path(mkdtemp(prefix=f"{case}-{shape}-", dir=out_dir))
    config = case_dir / "config.json"
    config.write_text(json.dumps({"operator": False, "telemetry": False}), encoding="utf-8")
    console = case_dir / "console.txt"
    if shape == "child":
        target = [crasher, case]
    else:
        target = [Path(sys._base_executable), GRANDCHILD, crasher, case]
    command = [binary, "exec", "-f", config, "--", *target]
    # Use Windows process necessities only; don't inherit product settings, tokens, or proxies.
    os_keys = ("SYSTEMROOT", "WINDIR", "PATH", "USERPROFILE", "LOCALAPPDATA", "COMSPEC")
    env = {key: environ[key] for key in os_keys if key in environ}
    env.update({
        "TEMP": str(case_dir),
        "TMP": str(case_dir),
        "MIRRORD_TEST_INTPROXY_ADDR": NO_PROXY_ADDRESS,
        # The layer still loads and installs its crash handler, with the remote features turned off.
        "MIRRORD_LAYER_TRACE_ONLY": "true",
        "MIRRORD_CHECK_VERSION": "false",
        "MIRRORD_PROGRESS_MODE": "off",
        # Crash records, dumps and reports go next to the layer logs, in the case's folder.
        "MIRRORD_LAYER_LOG_PATH": str(case_dir),
        "MIRRORD_LOG": "info,utils_win::diagnostics=debug",
    })
    print(f"== {case} as {shape}: evidence in {case_dir}", flush=True)
    root_pid, observed, still_active = launch_on_inactive_desktop(command, env, console)
    print(f"mirrord CLI pid={root_pid} exit=0x{observed & 0xFFFFFFFF:08X}")
    print(f"processes still in job after {MONITOR_TIMEOUT_SECONDS}s (ended by job close): {still_active}")
    for path in sorted(case_dir.rglob("*")):
        if path.is_file():
            print(f"  file {path.relative_to(case_dir)} size={path.stat().st_size}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="the mirrord.exe to run")
    parser.add_argument("--out", type=Path, default=SCRIPT_DIR / "runs",
                        help="holds crasher.exe; each case writes a folder here (default: ./runs)")
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--shape", choices=SHAPES, action="append")
    args = parser.parse_args()
    out_dir = args.out.resolve()
    crasher = out_dir / "crasher.exe"
    for shape in args.shape or ["child"]:
        for case in args.case or CASES:
            run_case(args.binary.resolve(), crasher, out_dir, case, shape)


if __name__ == "__main__":
    main()
