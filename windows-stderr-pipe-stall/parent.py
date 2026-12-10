"""The app: a Python parent runs PowerShell with piped stdout and stderr, then reads both.

This is the ordinary, correct way to capture a child's output in Python. `Popen` returns only once
`CreateProcess` does, and `communicate()` starts reading the pipes after that. Under mirrord, the
`CreateProcess` hook injects the layer into the child before returning, so any layer write to the
child's stderr happens while nobody reads the pipe yet.
"""

import argparse
import subprocess
from pathlib import Path
from time import perf_counter

# Prints one short line to stdout and nothing to stderr, so any stderr byte comes from mirrord.
POWERSHELL_COMMAND = [
    "powershell", "-NoProfile", "-NonInteractive", "-Command", "Write-Output ok",
]
COMMUNICATE_TIMEOUT_SECONDS = 120


def run_once(run_number, output_dir):
    started = perf_counter()
    child = subprocess.Popen(
        POWERSHELL_COMMAND,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    # With the bug, this is where the 30 s goes: `Popen` is still inside `CreateProcess`.
    popen_ms = (perf_counter() - started) * 1000
    stdout, stderr = child.communicate(timeout=COMMUNICATE_TIMEOUT_SECONDS)
    total_ms = (perf_counter() - started) * 1000

    # Saved as raw bytes, so the runner can compare them with a run without mirrord.
    (output_dir / f"child-{run_number}.stdout.bin").write_bytes(stdout)
    (output_dir / f"child-{run_number}.stderr.bin").write_bytes(stderr)
    print(
        f"parent: run={run_number} pid={child.pid} popen_ms={popen_ms:.0f} "
        f"total_ms={total_ms:.0f} rc={child.returncode} "
        f"stdout={stdout.decode(errors='replace').strip()!r} stderr_bytes={len(stderr)}",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--output-dir", type=Path, default=Path.cwd())
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for run_number in range(1, args.runs + 1):
        run_once(run_number, args.output_dir)


if __name__ == "__main__":
    main()
