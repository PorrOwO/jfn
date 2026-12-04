#!/usr/bin/env python3
"""External wall-clock guard for the running definitive campaign; never edits data."""
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

PARENT = int(sys.argv[1])
LIMIT_S = 30 * 60
TARGETS = ("test1_performance.py", "test2_visibility.py", "test3_partition.py",
           "/scale.sh")


def report(message):
    print(f"{datetime.now(timezone.utc).isoformat()} {message}", flush=True)


def processes():
    rows = subprocess.check_output(
        ["ps", "-eo", "pid=,ppid=,etimes=,args="], text=True)
    result = []
    for row in rows.splitlines():
        parts = row.strip().split(None, 3)
        if len(parts) == 4:
            result.append((int(parts[0]), int(parts[1]), int(parts[2]), parts[3]))
    return result


report(f"watchdog started parent={PARENT} limit={LIMIT_S}s per direct test/deploy subprocess")
while True:
    rows = processes()
    parent = next((p for p in rows if p[0] == PARENT), None)
    if not parent or "run.py definitive-all" not in parent[3]:
        report("campaign parent exited; watchdog done")
        break
    for pid, ppid, elapsed, cmd in rows:
        if ppid != PARENT or not any(marker in cmd for marker in TARGETS):
            continue
        if elapsed < LIMIT_S:
            continue
        report(f"LIMIT_EXCEEDED pid={pid} elapsed_s={elapsed} command={cmd}; sending SIGTERM")
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        time.sleep(20)
        if any(p[0] == pid and p[1] == PARENT for p in processes()):
            report(f"pid={pid} did not exit after SIGTERM; sending SIGKILL")
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        # Parent's normal subprocess error handling and finally block stop the lab.
        break
    time.sleep(15)
