"""Send Ctrl+C to the console of a process (Windows), so a Java program runs its shutdown hooks: the clean broker
stop of fault test B1. kafka-server-stop.bat cannot be used: it relies on wmic, which this Windows build lacks, and
wmic "delete" terminates the process without shutdown hooks anyway.

    python paper\\eval\\ctrl_c.py <pid>       exit 0 if the event was sent
"""

import ctypes
import sys

CTRL_C_EVENT = 0


def main() -> int:
    pid = int(sys.argv[1])
    k = ctypes.windll.kernel32
    k.FreeConsole()
    if not k.AttachConsole(pid):
        print(f"AttachConsole({pid}) failed: {ctypes.GetLastError()}")
        return 1
    k.SetConsoleCtrlHandler(None, True)          # this helper ignores the event it sends
    ok = k.GenerateConsoleCtrlEvent(CTRL_C_EVENT, 0)
    k.FreeConsole()
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
