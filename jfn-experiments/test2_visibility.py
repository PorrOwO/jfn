#!/usr/bin/env python3
"""Poll worker1 and worker2 concurrently, referenced to one upload completion."""
import json
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from common import code, require_runner_only


def execute(run):
    p = run.config["test2"]
    require_runner_only(run)
    function = f"exp2_{run.id.replace('-', '_')}_{uuid.uuid4().hex[:6]}"
    run.functions.add(function)
    for cycle in range(p["cycles"]):
        version = f"v{cycle}_{uuid.uuid4().hex[:6]}"
        upload = run.request("worker0", "put", function,
                             {"name": function, "code": code(version)}, version,
                             phase="update", timeout=p["request_timeout_s"], cycle=cycle)
        if upload["outcome"] != "success":
            run.event("cycle", "worker1", function, version, outcome="censored",
                      error="upload_failed", phase="update", cycle=cycle)
            run.event("cycle", "worker2", function, version, outcome="censored",
                      error="upload_failed", phase="update", cycle=cycle)
            continue
        reference = upload["end_ns"]
        barrier = threading.Barrier(2)

        def poll(worker):
            first = None
            stale = 0
            attempts = []
            while time.monotonic_ns() - reference < p["deadline_s"] * 1e9:
                if first is None:
                    barrier.wait(timeout=5)
                item = run.request(worker, "op", function, {"fn": function, "data": ""},
                                   version, phase="poll", timeout=p["request_timeout_s"], cycle=cycle)
                attempts.append(item)
                if first is None:
                    first = item["start_ns"]
                if item["outcome"] == "success" and item["observed_version"] == version:
                    break
                if item["outcome"] == "success" and item["observed_version"] != version:
                    stale += 1
                time.sleep(p["poll_interval_s"])
            completed = bool(attempts and attempts[-1]["outcome"] == "success"
                             and attempts[-1]["observed_version"] == version)
            row = run.event("cycle", worker, function, version,
                            version if completed else (attempts[-1]["observed_version"] if attempts else None),
                            reference, attempts[-1]["end_ns"] if attempts else time.monotonic_ns(),
                            "success" if completed else "censored", None,
                            None if completed else "deadline", "update", cycle=cycle, stale=stale,
                            poll_errors=sum(a["outcome"] == "error" for a in attempts),
                            poll_timeouts=sum(a["outcome"] == "timeout" for a in attempts),
                            first_poll_delay_ms=(first - reference) / 1e6 if first else None)
            return attempts, row

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(poll, worker) for worker in ("worker1", "worker2")]
            (a1, _), (a2, _) = [future.result() for future in futures]
        overlap = any(max(a["start_ns"], b["start_ns"]) < min(a["end_ns"], b["end_ns"])
                      for a in a1 for b in a2)
        run.event("poll_overlap", None, function, version, outcome="success" if overlap else "error",
                  error=None if overlap else "no_overlapping_requests", phase="update", cycle=cycle)
        if not overlap:
            raise RuntimeError(f"cycle {cycle}: independent polls did not overlap")
    require_runner_only(run)


if __name__ == "__main__":
    from run import run_one
    sys.exit(run_one("test2", execute))
