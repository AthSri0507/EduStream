"""Keeps Windows from idle sleep for a number of hours (no admin needed). Lid close or shutdown still stop it."""
import ctypes
import sys
import time

ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
hours = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
end = time.time() + hours * 3600
ok = ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
print("keep-awake set" if ok else "keep-awake FAILED", flush=True)
while time.time() < end:
    time.sleep(60)
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
print("keep-awake released", flush=True)
