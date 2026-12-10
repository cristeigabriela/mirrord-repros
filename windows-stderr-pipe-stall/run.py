# /// script
# requires-python = "==3.11.*"
# dependencies = ["pywin32==312"]
# ///
"""Run parent.py under one mirrord.exe, isolated, and check whether PowerShell's start stalls.

Each case runs `mirrord exec -- python parent.py` on an inactive desktop, in a kill-on-close job
object, with no cluster. One extra run without mirrord gives the bytes PowerShell really writes,
so each case can check that mirrord left the app's output alone.
"""

import argparse
import json
import re
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, IntEnum
from hashlib import sha256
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
PARENT_SCRIPT = SCRIPT_DIR / "parent.py"
# Each stalled child costs the parent's 30 s injection wait; leave room for that per run.
ROOT_TIMEOUT_PER_RUN_MS = 45_000
ROOT_TIMEOUT_BASE_MS = 60_000
VERSION_TIMEOUT_MS = 30_000
LEFTOVER_TIMEOUT_SECONDS = 15
JOB_POLL_INTERVAL_SECONDS = 0.05
# With this set, `mirrord exec` uses this address instead of starting an agent and internal proxy,
# so no cluster is needed. Nothing listens there; trace-only mode below never connects.
NO_PROXY_ADDRESS = "127.0.0.1:1"
# A healthy PowerShell start under mirrord takes well under a second; the bug costs ~30 s.
STALL_THRESHOLD_MS = 10_000
# The layer's first log line, written from `DllMain`, long before the layer reports ready.
PRE_READY_EVENT = "layer loading"
PARENT_LINE = re.compile(r"parent: run=(\d+) pid=(\d+) popen_ms=(\d+) .*stderr_bytes=(\d+)")
LOG_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+")
VERSION = re.compile(r"\b(\d+\.\d+\.\d+)\b")
# Only what Windows processes need; no product settings, tokens or proxies from this shell.
OS_ENVIRONMENT_KEYS = ("SYSTEMROOT", "WINDIR", "PATH", "USERPROFILE", "LOCALAPPDATA", "COMSPEC")


class ExitCode(IntEnum):
    SUCCESS = 0
    FAILURE = 1


class Outcome(Enum):
    PASS = "pass"
    FAIL = "FAIL"


class ReproError(Exception):
    """Base for every failure this script raises."""


class IsolatedLaunchError(ReproError):
    def __init__(self, program, pid, reason):
        super().__init__(f"isolated {Path(program).name} pid {pid}: {reason}")
        self.pid = pid
        self.reason = reason


class VersionUnknownError(ReproError):
    def __init__(self, binary, output):
        super().__init__(f"no version in `{binary} --version` output: {output!r}")
        self.binary = binary
        self.output = output


class IncompleteRunError(ReproError):
    def __init__(self, label, reported, expected):
        super().__init__(f"{label}: {reported}/{expected} runs reported; see its console.txt")
        self.reported = reported
        self.expected = expected


@dataclass
class ChildRun:
    pid: int
    popen_ms: int
    stdout: bytes
    stderr: bytes


def image_name(pid):
    try:
        process = win32api.OpenProcess(
            win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid,
        )
    except Win32Error as error:
        return f"<{error.strerror}>"
    try:
        return Path(win32process.GetModuleFileNameEx(process, None)).name
    except Win32Error as error:
        return f"<{error.strerror}>"
    finally:
        process.Close()


def wait_for_job(job):
    """Wait for the tree to exit; name what's left. Closing the job ends it (kill-on-close)."""
    deadline = monotonic() + LEFTOVER_TIMEOUT_SECONDS
    while monotonic() < deadline:
        counts = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)
        if not counts["ActiveProcesses"]:
            return
        sleep(JOB_POLL_INTERVAL_SECONDS)
    pids = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList)
    left = ", ".join(f"{image_name(pid)}({pid})" for pid in pids)
    print(f"  still running {LEFTOVER_TIMEOUT_SECONDS} s after the root exited, ended by the job: {left}")


def launch_isolated(command, environment, console_log, timeout_ms):
    """Run `command` where it can never take focus, and end its whole tree afterward.

    A desktop that is never switched to can't show a window to the user, so nothing steals focus.
    The job holds every descendant (mirrord's monitor too) and kills them all when it closes.
    """
    executable = command[0]
    desktop_name = f"mirrord-stderr-stall-{uuid4()}"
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
        # The root's own stdout and stderr go to a file, which never fills, so only the
        # PowerShell children's pipes can stall.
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
        if win32event.WaitForSingleObject(process, timeout_ms) != win32event.WAIT_OBJECT_0:
            raise IsolatedLaunchError(executable, pid, "timed out")
        exit_code = win32process.GetExitCodeProcess(process)
        wait_for_job(job)
        return exit_code


def os_environment(temp_dir):
    environment = {key: environ[key] for key in OS_ENVIRONMENT_KEYS if key in environ}
    # Everything mirrord or PowerShell writes to %TEMP% lands in this case's folder.
    environment.update({"TEMP": str(temp_dir), "TMP": str(temp_dir)})
    return environment


def mirrord_version(binary, output_dir):
    scratch = Path(mkdtemp(prefix="version-", dir=output_dir))
    console = scratch / "console.txt"
    environment = os_environment(scratch) | {"MIRRORD_CHECK_VERSION": "false"}
    launch_isolated([binary, "--version"], environment, console, VERSION_TIMEOUT_MS)
    text = console.read_text(encoding="utf-8", errors="replace")
    if not (match := VERSION.search(text)):
        raise VersionUnknownError(binary, text)
    return match.group(1)


def run_parent(command_prefix, environment, case_dir, label, runs):
    """Run parent.py (under `command_prefix`), and return what each PowerShell child wrote."""
    console = case_dir / "console.txt"
    command = [*command_prefix, PARENT_SCRIPT, "--runs", str(runs), "--output-dir", case_dir]
    timeout_ms = ROOT_TIMEOUT_BASE_MS + runs * ROOT_TIMEOUT_PER_RUN_MS
    exit_code = launch_isolated(command, environment, console, timeout_ms)

    children = []
    for line in console.read_text(encoding="utf-8", errors="replace").splitlines():
        if not (match := PARENT_LINE.search(line)):
            continue
        print(f"  {line}")
        run_number, pid, popen_ms, _ = (int(group) for group in match.groups())
        children.append(ChildRun(
            pid=pid,
            popen_ms=popen_ms,
            stdout=(case_dir / f"child-{run_number}.stdout.bin").read_bytes(),
            stderr=(case_dir / f"child-{run_number}.stderr.bin").read_bytes(),
        ))
    if len(children) != runs:
        raise IncompleteRunError(label, len(children), runs)
    return children, exit_code


def setup_gap(log_file):
    """Seconds from `layer configuration` to `DetourGuard initialized` in one layer log."""
    marks = {}
    for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        for mark in ("layer configuration", "DetourGuard initialized"):
            if mark in line and mark not in marks:
                stamp = LOG_TIMESTAMP.search(line)
                if stamp:
                    marks[mark] = datetime.fromisoformat(stamp.group(0)[:26])
    if len(marks) != 2:
        return None
    return (marks["DetourGuard initialized"] - marks["layer configuration"]).total_seconds()


def own_log_holds_pre_ready_event(case_dir, pid):
    """Whether the layer log file that belongs to `pid` holds the layer's first `DllMain` line.

    Searched recursively, and matched by the pid in the name or in the text, so a build that
    names or nests its log files differently is still checked.
    """
    pid_in_name = re.compile(rf"pid{pid}(?!\d)")
    pid_in_text = re.compile(rf"\bpid={pid}(?!\d)")
    for log_file in case_dir.rglob("mirrord-layer_*"):
        if not log_file.is_file():
            continue
        text = log_file.read_text(encoding="utf-8", errors="replace")
        if pid_in_name.search(log_file.name) or pid_in_text.search(text):
            return PRE_READY_EVENT in text
    return False


def outcome(passed):
    return Outcome.PASS if passed else Outcome.FAIL


def run_case(binary, version, log_value, runs, python, baseline, output_dir):
    log_label = log_value or "unset"
    safe_label = re.sub(r"[^A-Za-z0-9]+", "_", log_label)
    case_dir = Path(mkdtemp(prefix=f"{version}-log-{safe_label}-", dir=output_dir))
    config = case_dir / "config.json"
    # No operator and no telemetry: the run must not reach anything outside this machine.
    config.write_text(json.dumps({"operator": False, "telemetry": False}), encoding="utf-8")
    environment = os_environment(case_dir) | {
        "MIRRORD_TEST_INTPROXY_ADDR": NO_PROXY_ADDRESS,
        # The layer installs its sinks and hooks as usual but never connects to a proxy.
        "MIRRORD_LAYER_TRACE_ONLY": "true",
        "MIRRORD_CHECK_VERSION": "false",
        "MIRRORD_PROGRESS_MODE": "off",
        # Layer log files go next to the case's other output.
        "MIRRORD_LAYER_LOG_PATH": str(case_dir),
    }
    if log_value:
        environment["MIRRORD_LOG"] = log_value
    print(f"{version} MIRRORD_LOG={log_label}: output in {case_dir}", flush=True)
    children, exit_code = run_parent(
        [binary, "exec", "-f", config, "--", python], environment, case_dir, log_label, runs,
    )

    for log_file in sorted(case_dir.rglob("mirrord-layer_*powershell*")):
        gap = setup_gap(log_file)
        gap_text = "markers not both logged" if gap is None else f"{gap:.2f} s"
        print(f"  layer log {log_file.name}: layer configuration -> DetourGuard initialized: {gap_text}")

    popen_max = max(child.popen_ms for child in children)
    stderr_max = max(len(child.stderr) for child in children)
    stalled = popen_max >= STALL_THRESHOLD_MS
    print(
        f"  verdict: {version} MIRRORD_LOG={log_label}: stall: {'yes' if stalled else 'no'}, "
        f"Popen max {popen_max} ms, stderr max {stderr_max} B, mirrord exit={exit_code}",
        flush=True,
    )

    # The checks a fixed build must pass; see "What a fixed build changes" in the README.
    differing = sum(
        (child.stdout, child.stderr) != (baseline.stdout, baseline.stderr) for child in children
    )
    with_event = sum(own_log_holds_pre_ready_event(case_dir, child.pid) for child in children)
    checks = {
        "no stall": outcome(not stalled),
        f"app output identical to no mirrord ({runs - differing}/{runs})": outcome(differing == 0),
        f"pre-ready event in own log file ({with_event}/{runs})": outcome(with_event == runs),
    }
    print("  checks: " + "; ".join(f"{name}: {result.value}" for name, result in checks.items()))
    return all(result is Outcome.PASS for result in checks.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="the mirrord.exe to test (a release or a local build)")
    parser.add_argument(
        "--log", action="append", dest="logs", metavar="VALUE",
        help="a MIRRORD_LOG value; repeat for several cases; 'none' leaves it unset "
        "(default: mirrord=trace, then none)",
    )
    parser.add_argument("--runs", type=int, default=3, help="PowerShell starts per case")
    parser.add_argument(
        "--output-dir", type=Path, default=SCRIPT_DIR / "cases",
        help="where each case's folder goes (default: ./cases)",
    )
    parser.add_argument(
        "--python", type=Path,
        help="Python for parent.py (default: the interpreter running this script)",
    )
    args = parser.parse_args()
    binary = args.binary.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    # The base interpreter, not a venv launcher, so mirrord's root is Python itself.
    python = args.python or Path(sys._base_executable)

    version = mirrord_version(binary, output_dir)
    digest = sha256(binary.read_bytes()).hexdigest()
    print(f"mirrord {version}, sha256 {digest}; parent Python {sys.version.split()[0]}", flush=True)

    baseline_dir = Path(mkdtemp(prefix="no-mirrord-", dir=output_dir))
    print(f"no mirrord: output in {baseline_dir}", flush=True)
    baseline_runs, _ = run_parent([python], os_environment(baseline_dir), baseline_dir, "no mirrord", 1)
    baseline = baseline_runs[0]

    passed = [
        run_case(
            binary, version, None if log_value == "none" else log_value, args.runs, python,
            baseline, output_dir,
        )
        for log_value in args.logs or ["mirrord=trace", "none"]
    ]
    print(f"summary: {sum(passed)}/{len(passed)} cases pass every check")
    return ExitCode.SUCCESS if all(passed) else ExitCode.FAILURE


if __name__ == "__main__":
    sys.exit(main())
