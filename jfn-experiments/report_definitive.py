#!/usr/bin/env python3
"""Audit definitive runs without changing raw data or generating thesis figures."""
import csv
import hashlib
import json
import statistics
from collections import Counter
from pathlib import Path

from common import ROOT
from summarize import table

BASE = ROOT / "results/definitive"
TESTS = ("test1", "test2", "test3")
SUMMARY_EXCLUSIONS = {
    "etcd/kollaps/test2/run-01": "user-requested: completed anomalous run excluded from descriptive summaries",
    "etcd/kollaps/test2/run-02": "user-requested: interrupted run excluded from descriptive summaries",
}
TEST2_ANALYSIS_RUNS = ("run-02-retry-01", "run-additional-01", "run-additional-02")


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def main():
    planned, supplemental, checks, raw_index, summaries, findings = [], [], [], [], [], []
    for backend in ("etcd", "couchdb"):
        for network in ("local", "kollaps"):
            for test in TESTS:
                directory = BASE / backend / network / test
                official = [f"run-{n:02d}" for n in range(1, 4)]
                extras = sorted(p.name for p in directory.iterdir()
                                if p.is_dir() and p.name not in official) if directory.exists() else []
                for run_id in official + extras:
                    run = BASE / backend / network / test / run_id
                    key = f"{backend}/{network}/{test}/{run_id}"
                    exists = run.is_dir()
                    manifest_file = run / "manifest.json"
                    event_file = run / "events.jsonl"
                    check_file = run / "validation.json"
                    manifest = json.loads(manifest_file.read_text()) if manifest_file.exists() else {}
                    events = [json.loads(line) for line in event_file.read_text().splitlines()] if event_file.exists() else []
                    validation = json.loads(check_file.read_text()) if check_file.exists() else {}
                    valid = validation.get("validated") is True
                    reason = list(validation.get("errors", []))
                    if exists and not valid and not reason:
                        interruption = run / "interruption.json"
                        reason = ([json.loads(interruption.read_text()).get("reason", "interrupted")]
                                  if interruption.exists() else
                                  ["run incomplete or validation not recorded"])
                    entry = {"run": key, "status": manifest.get("status", "not_started"),
                             "executed": exists, "validated": valid,
                             "included_in_summary": valid and key not in SUMMARY_EXCLUSIONS,
                             "summary_exclusion_reason": SUMMARY_EXCLUSIONS.get(key),
                             "reasons": reason, "event_count": len(events),
                             "started_utc": manifest.get("started_utc"),
                             "finished_utc": manifest.get("finished_utc")}
                    (planned if run_id in official else supplemental).append(entry)
                    if exists:
                        checks.append({"run": key, "status": manifest.get("status", "unknown"),
                                       "validated": valid, "event_count": len(events),
                                       "reasons": "; ".join(reason),
                                       "included_in_summary": entry["included_in_summary"],
                                       "summary_exclusion_reason": entry["summary_exclusion_reason"] or ""})
                    if not valid:
                        if exists:
                            findings.append(f"{key}: incomplete/invalid ({'; '.join(reason)})")
                        continue
                    if key in SUMMARY_EXCLUSIONS:
                        findings.append(f"{key}: {SUMMARY_EXCLUSIONS[key]}; raw observations retained")
                        continue
                    result = table(test, backend, network, run_id, manifest, events)
                    result["classification"] = "planned" if run_id in official else "supplemental"
                    if backend == "couchdb" and test == "test3":
                        evidence = BASE / "couchdb/http-access-evidence/put-status-reconciliation.json"
                        if evidence.exists():
                            source = json.loads(evidence.read_text())
                            put_rows = [e for e in source["rows"]
                                        if e["run"] == f"{network}/test3/{run_id}"]
                            if put_rows:
                                result["historical_server_put_statuses"] = {
                                    "source": str(evidence.relative_to(ROOT)),
                                    "note": "CouchDB access-log codes, separately reconciled; original "
                                            "Catalog unknown events remain unchanged; not proof of client reply",
                                    "verified": dict(Counter(str(e["http_status"]) for e in put_rows
                                                             if e["correlation"] == "unique")),
                                    "unmatched": sum(e["correlation"] != "unique" for e in put_rows),
                                }
                    result["event_counts"] = {
                        "outcomes": dict(Counter(e["outcome"] for e in events)),
                        "operations": dict(Counter(e["operation"] for e in events)),
                        "application_errors": sum(e["operation"] in ("op", "put")
                                                  and e["outcome"] == "error" for e in events),
                        "client_timeouts": sum(e["operation"] in ("op", "put")
                                               and e["outcome"] == "timeout" for e in events),
                        "stale_responses": sum(
                            e["operation"] == "op" and e["phase"] == "poll"
                            and e["outcome"] == "success"
                            and e["observed_version"] != e["expected_version"] for e in events),
                        "censored_cycles": sum(e["operation"] == "cycle"
                                               and e["outcome"] == "censored" for e in events),
                        "cleanup_errors": sum(e["operation"] == "remove"
                                              and e["outcome"] != "success" for e in events),
                    }
                    summaries.append(result)
                    if test == "test2":
                        for row in result["rows"]:
                            if row["censored"] or row["poll_errors"] or row["poll_timeouts"]:
                                findings.append(f"{key} {row['worker']}: {row['censored']} censored; "
                                                f"{row['poll_errors']} poll errors, "
                                                f"{row['poll_timeouts']} poll timeouts")
                    if test == "test3":
                        during = Counter((e["worker"], e["operation"], e["outcome"])
                                         for e in events if e["phase"] == "during"
                                         and e["operation"] in ("put", "op")
                                         and e["outcome"] != "success")
                        if during:
                            findings.append(f"{key}: partition client outcomes {dict((str(k), v) for k, v in during.items())}; "
                                            f"final ordinary backend versions={manifest.get('backend_versions_final')}")
                    if result["event_counts"]["cleanup_errors"]:
                        findings.append(f"{key}: {result['event_counts']['cleanup_errors']} failed cleanup removes")
    # Index raw inputs only; omit generated reports so regenerating them does
    # not change their own checksums. Includes interrupted and supplemental runs.
    for path in sorted(BASE.rglob("*")):
        run_artifact = any(part.startswith("run-") for part in path.relative_to(BASE).parts[:-1])
        deployment_log = path.name.startswith(("deployment-", "kollaps-stop-"))
        if not path.is_file() or not (run_artifact or deployment_log or
                                      path.name == "campaign-preflight.json" or
                                      path.is_relative_to(BASE / "couchdb/http-access-evidence")):
            continue
        raw_index.append({"path": str(path.relative_to(ROOT)), "bytes": path.stat().st_size,
                          "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    analysis_mapping = {}
    for entry in planned:
        key = entry["run"]
        if key.startswith("etcd/kollaps/test2/"):
            n = int(key.rsplit("-", 1)[1])
            analysis_mapping[key] = f"etcd/kollaps/test2/{TEST2_ANALYSIS_RUNS[n-1]}"
        else:
            analysis_mapping[key] = key
    available = {f"{r['backend']}/{r['network']}/{r['test']}/{r['run']}"
                 for r in summaries}
    selected = set(analysis_mapping.values())
    write_json(BASE / "campaign-manifest.json", {
        "planned_runs": 36, "executed_runs": sum(r["executed"] for r in planned),
        "validated_runs": sum(r["validated"] for r in planned), "runs": planned,
        "supplemental_runs": supplemental,
        "summary_exclusions": SUMMARY_EXCLUSIONS,
        "analysis_run_mapping": analysis_mapping,
        "analysis_selected_runs": len(selected),
        "analysis_selected_validated_runs": len(selected & available),
        "analysis_selection_note": "User selected the three new etcd/Kollaps Test 2 runs instead "
                                   "of original run-01 (anomalous), run-02 (interrupted), and "
                                   "unstarted run-03. Original runs and all raw data remain indexed.",
        "planned_run_03_etcd_kollaps_test2_is_missing": not (
            BASE / "etcd/kollaps/test2/run-03").exists(),
        "preflight": "results/definitive/campaign-preflight.json"})
    with (BASE / "validation-table.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=("run", "status", "validated",
                                                   "included_in_summary", "summary_exclusion_reason",
                                                   "event_count", "reasons"))
        writer.writeheader()
        writer.writerows(checks)
    write_json(BASE / "raw-data-index.json", raw_index)
    write_json(BASE / "per-run-summary.json", summaries)
    grouped = {}
    for record in summaries:
        actual = f"{record['backend']}/{record['network']}/{record['test']}/{record['run']}"
        if actual not in selected:
            continue
        group_key = f"{record['backend']}/{record['network']}/{record['test']}"
        group = grouped.setdefault(group_key, {"runs": [], "event_counts": Counter(),
                                               "metric_by_destination": {}})
        group["runs"].append(record["run"])
        group["event_counts"].update({
            name: count for name, count in record["event_counts"].items()
            if isinstance(count, int)})
        for name in ("outcomes", "operations"):
            group["event_counts"].update({
                f"{name}/{kind}": count
                for kind, count in record["event_counts"][name].items()})
        for row in record["rows"]:
            destination = "/".join(str(row.get(field)) for field in
                                   ("phase", "operation", "worker") if row.get(field) is not None)
            for metric in ("p95_ms", "median_ms"):
                if row.get(metric) is not None:
                    group["metric_by_destination"].setdefault(destination, {}).setdefault(metric, []).append(row[metric])
    for group in grouped.values():
        group["event_counts"] = dict(group["event_counts"])
        group["metric_by_destination"] = {
            destination: {metric: {"per_run": values,
                                   "median_of_run_statistics": statistics.median(values),
                                   "range": [min(values), max(values)]}
                          for metric, values in measures.items()}
            for destination, measures in group["metric_by_destination"].items()}
    write_json(BASE / "across-run-summary.json", grouped)
    (BASE / "unexpected-findings.txt").write_text(
        "\n".join(findings or ["No noteworthy request anomalies captured so far."]) + "\n"
        + "Interpretation requires technical review; client timeouts do not prove backend failure.\n")
    print(f"Recorded {sum(r['executed'] for r in planned)}/36 executed, "
          f"{sum(r['validated'] for r in planned)}/36 validated; no figures generated.")


if __name__ == "__main__":
    main()
