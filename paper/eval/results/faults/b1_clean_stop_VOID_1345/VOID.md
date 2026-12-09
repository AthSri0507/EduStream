B1 attempt of 3 Dec 2026, 13:41-13:47 IST: void (harness failure, not a scenario outcome).

Ctrl+C was sent to the broker JVM (pid 33396) at 13:45:30 (ctrl_c.py rc 0) but the JVM ignored it: the
harness ran from a background shell, so every process it started inherited "Ctrl+C ignored"
(CREATE_NEW_PROCESS_GROUP). No shutdown line in the Kafka server log. After the 120 s wait the old harness
killed the broker window (taskkill /F), i.e. an unintended hard kill, and the run was stopped by hand before the
restart. The committed-offset snapshot also failed (kafka-python 3.x API names). Fixed in fault_harness.py:
SetConsoleCtrlHandler(None, False) before start_all (verified on a dummy process: ignored before, delivered after);
the trial now aborts if a clean stop does not close the port; offsets via list_group_offsets/list_groups.
The criteria of B1 are unchanged.
