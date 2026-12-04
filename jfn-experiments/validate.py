#!/usr/bin/env python3
"""Check mandatory evidence, including failure rows, before any summaries."""
import json
import sys
from pathlib import Path

REQUIRED = {"test", "run", "backend", "network", "worker", "operation", "function",
            "expected_version", "observed_version", "start_ns", "end_ns",
            "duration_ms", "utc", "outcome", "http_status", "error_class", "phase"}


def validate_run(path):
    path = Path(path)
    manifest = json.loads((path / "manifest.json").read_text())
    events = [json.loads(line) for line in (path / "events.jsonl").read_text().splitlines()]
    errors = []
    if manifest.get("status") != "completed" or not events:
        errors.append("run failed/incomplete or no events")
    for index, row in enumerate(events):
        missing = REQUIRED - row.keys()
        if missing:
            errors.append(f"event {index}: missing {sorted(missing)}")
        if row.get("start_ns") and row.get("end_ns") and row["end_ns"] < row["start_ns"]:
            errors.append(f"event {index}: end before start")
        if row.get("operation") in ("put", "op") and row.get("outcome") is None:
            errors.append(f"event {index}: unclassified request")
    test = manifest["test"]
    if test == "test1":
        found = {(e["operation"], e["worker"]) for e in events if e["phase"] in ("steady", "cold_start")}
        required = {("put", "worker0")} | {("op", w) for w in ("worker0", "worker1", "worker2", "nginx")}
        if not required <= found:
            errors.append(f"missing operation/destination: {required - found}")
        planned = manifest["parameters"]["test1"]
        counts = {
            "uploads": sum(e["operation"] == "put" and e["phase"] == "steady" for e in events),
            "steady_invocations": sum(e["operation"] == "op" and e["phase"] == "steady" for e in events),
            "cold_invocations": sum(e["operation"] == "op" and e["phase"] == "cold_start" for e in events),
        }
        expected = {"uploads": planned["uploads"],
                    "steady_invocations": 4 * planned["invocations_per_destination"],
                    "cold_invocations": 4}
        if counts != expected:
            errors.append(f"Locust pass not exactly once: observed {counts}, expected {expected}")
        if any(e["worker"] == "nginx" and "nginx_upstream" not in e
               for e in events if e["operation"] == "op"):
            errors.append("nginx upstream attribution unspecified")
    if test == "test2":
        cycles = [e for e in events if e["operation"] == "cycle"]
        if len(cycles) != 2 * manifest["parameters"]["test2"]["cycles"]:
            errors.append("missing per-worker cycles")
        if any(e["outcome"] != "success" for e in events if e["operation"] == "poll_overlap"):
            errors.append("worker polls did not overlap")
        if any("first_poll_delay_ms" not in e for e in cycles if e["error_class"] != "upload_failed"):
            errors.append("missing first poll delay")
    if test == "test3":
        if not any(e["operation"] == "partition_verify" and e["outcome"] == "success" for e in events):
            errors.append("partition not verified")
        if not any(e["operation"] == "heal_verify" and e["outcome"] == "success" for e in events):
            errors.append("heal not verified")
        if not {"before", "during", "after"} <= {e["phase"] for e in events if e["operation"] == "op"}:
            errors.append("missing application phase")
        if not any(e["operation"] == "backend_read" for e in events):
            errors.append("missing backend version observations")
        if "heal_completed_ns" not in manifest:
            errors.append("missing heal timestamp")
    record = {"validated": not errors, "errors": errors, "event_count": len(events)}
    (path / "validation.json").write_text(json.dumps(record, indent=2) + "\n")
    print(f"{path}: {'PASS' if not errors else 'FAIL ' + '; '.join(errors)}")
    return not errors


if __name__ == "__main__":
    sys.exit(0 if validate_run(sys.argv[1]) else 1)
