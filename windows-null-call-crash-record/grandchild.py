"""Run the crasher as a grandchild of the mirrord CLI, and report its exit code."""

import ctypes
import subprocess
import sys

SEM_FAILCRITICALERRORS = 0x0001
SEM_NOGPFAULTERRORBOX = 0x0002


def main():
    # Inherited by the crasher, so no Windows Error Reporting dialog can appear for either.
    ctypes.windll.kernel32.SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX)
    crasher, mode = sys.argv[1], sys.argv[2]
    result = subprocess.run([crasher, mode], check=False)
    print(f"grandchild: crasher exit=0x{result.returncode & 0xFFFFFFFF:08X}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
