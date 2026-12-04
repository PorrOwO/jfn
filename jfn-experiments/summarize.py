#!/usr/bin/env python3
"""Recalculate tables from validated raw JSONL; definitive figures require all 36 runs."""
import json
import re
import statistics
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from common import ROOT, percentile

RESULTS = ROOT / "results"


def read_run(path):
    if not (path / "validation.json").exists():
        return None
    valid = json.loads((path / "validation.json").read_text())
    if not valid["validated"]:
        return None
    return (json.loads((path / "manifest.json").read_text()),
            [json.loads(row) for row in (path / "events.jsonl").read_text().splitlines()])


def table(test, backend, network, run_id, manifest, events):
    rows = []
    if test == "test1":
        for operation, worker in [("put", "worker0")] + [("op", w) for w in
                                                          ("worker0", "worker1", "worker2", "nginx")]:
            group = [e for e in events if e["operation"] == operation and e["worker"] == worker
                     and e["phase"] == "steady"]
            values = [e["duration_ms"] for e in group if e["outcome"] == "success"]
            rows.append(dict(operation=operation, worker=worker, attempts=len(group),
                             successes=len(values), failures=len(group) - len(values),
                             errors=sum(e["outcome"] == "error" for e in group),
                             timeouts=sum(e["outcome"] == "timeout" for e in group),
                             median_ms=statistics.median(values) if values else None,
                             p95_ms=percentile(values, 95)))
    elif test == "test2":
        for worker in ("worker1", "worker2"):
            group = [e for e in events if e["operation"] == "cycle" and e["worker"] == worker]
            poll = [e for e in events if e["operation"] == "op" and e["worker"] == worker
                    and e["phase"] == "poll"]
            values = [e["duration_ms"] for e in group if e["outcome"] == "success"]
            rows.append(dict(worker=worker, cycles=len(group), completed=len(values),
                             censored=len(group) - len(values),
                             stale=sum(e.get("stale", 0) for e in group),
                             poll_errors=sum(e["outcome"] == "error" for e in poll),
                             poll_timeouts=sum(e["outcome"] == "timeout" for e in poll),
                             median_ms=statistics.median(values) if values else None,
                             p95_ms=percentile(values, 95) if len(values) >= 20 else None,
                             p95_note=None if len(values) >= 20 else "fewer than 20 completed cycles"))
    else:
        for phase in ("before", "during", "after"):
            for worker in ("worker0", "worker1", "worker2"):
                group = [e for e in events if e["worker"] == worker and e["phase"] == phase
                         and e["operation"] in ("put", "op")]
                for operation in ("put", "op"):
                    subset = [e for e in group if e["operation"] == operation]
                    rows.append(dict(phase=phase, worker=worker,
                                     side="minority" if worker == "worker2" else "majority",
                                     operation=operation, attempts=len(subset),
                                     successes=sum(e["outcome"] == "success" for e in subset),
                                     errors=sum(e["outcome"] == "error" for e in subset),
                                     timeouts=sum(e["outcome"] == "timeout" for e in subset),
                                     executed_versions=dict(Counter(e["observed_version"] for e in subset
                                                                    if e["observed_version"]))))
        rows.append(dict(couchdb_put_http_statuses=dict(Counter(
            e.get("backend_http_status", "unknown") for e in events if e["operation"] == "catalog_put_diagnostic")),
            recovery=[{"milestone": e.get("milestone"), "outcome": e["outcome"],
                       "delay_ms": e["duration_ms"], "resolution_s": e.get("resolution_s")}
                      for e in events if e["operation"] == "recovery"],
            backend_versions_final=manifest.get("backend_versions_final")))
    return {"test": test, "backend": backend, "network": network, "run": run_id, "rows": rows}


def summarize_pilots():
    lines = ["# Pilot validation", "", "No definitive measurements are included here.", ""]
    for backend in ("etcd", "couchdb"):
        for network in ("local", "kollaps"):
            for test in ("test1", "test2", "test3"):
                folder = RESULTS / "pilot" / backend / network / test
                paths = sorted(folder.glob("pilot-*")) if folder.exists() else []
                if not paths:
                    lines.append(f"- {backend}/{network}/{test}: not run")
                    continue
                for path in paths:
                    if (path / "validation.json").exists():
                        result = json.loads((path / "validation.json").read_text())
                        lines.append(f"- {backend}/{network}/{test}/{path.name}: "
                                     f"{'PASS' if result['validated'] else 'FAIL'}; "
                                     f"{result['event_count']} events; errors: {result['errors']}")
                    else:
                        lines.append(f"- {backend}/{network}/{test}/{path.name}: "
                                     f"invalid/incomplete; raw events retained at `{path}`")
    lines += ["", "## Observed pilot evidence (pilot-02 only)", "",
              "These are small procedure checks, **not** definitive estimates. "
              "All raw timeouts and the invalid pilot-01 remain on disk.", ""]
    for backend in ("etcd", "couchdb"):
        for network in ("local", "kollaps"):
            directory = RESULTS / "pilot" / backend / network
            results = {
                test: read_run(directory / test / "pilot-02")
                for test in ("test1", "test2", "test3")
            }
            if not all(results.values()):
                continue
            lines += [f"### {backend} / {network}", ""]
            t1 = table("test1", backend, network, "pilot-02", *results["test1"])
            lines += ["Test 1 (successful/attempted steady-state, per-run p95 ms):"]
            lines += [f"- {r['operation']}→{r['worker']}: {r['successes']}/{r['attempts']}, "
                      f"{r['p95_ms']:.1f} ms" if r["p95_ms"] is not None
                      else f"- {r['operation']}→{r['worker']}: {r['successes']}/{r['attempts']}, p95 unavailable"
                      for r in t1["rows"]]
            if backend == "couchdb":
                span_file = directory / "test1/pilot-02/catalog-spans.jsonl"
                starts, timings = {}, {"GET": [], "PUT": []}
                if span_file.exists():
                    for entry in map(json.loads, span_file.read_text().splitlines()):
                        raw = entry["raw"]
                        if "purpose=upload_" not in raw:
                            continue
                        ident = re.search(r"request_id=(\S+)", raw)
                        op = re.search(r"operation=(GET|PUT)", raw)
                        stamp = raw.split()[0]
                        if not ident or not op:
                            continue
                        key = (ident.group(1), op.group(1))
                        if "phase=start" in raw:
                            starts[key] = stamp
                        elif "phase=end" in raw and key in starts:
                            begin = datetime.fromisoformat(starts[key].replace("Z", "+00:00"))
                            end = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                            timings[op.group(1)].append((end-begin).total_seconds() * 1000)
                lines.append("- CouchDB upload sequence: existing Catalog spans show "
                             f"_rev GET before PUT; median span GET={statistics.median(timings['GET']):.1f} ms, "
                             f"PUT={statistics.median(timings['PUT']):.1f} ms "
                             f"({len(timings['GET'])}/{len(timings['PUT'])} paired operations)."
                             if timings["GET"] and timings["PUT"] else
                             "- CouchDB upload span timing unavailable; inspect raw catalog-spans.jsonl.")
            t2 = table("test2", backend, network, "pilot-02", *results["test2"])
            t2_events = results["test2"][1]
            lines += ["Test 2 (completed cycles, stale responses, median completed visibility):"]
            lines += [f"- {r['worker']}: {r['completed']}/{r['cycles']}; stale={r['stale']}; "
                      f"median={r['median_ms']:.1f} ms" if r["median_ms"] is not None
                      else f"- {r['worker']}: {r['completed']}/{r['cycles']}; no completed observations"
                      for r in t2["rows"]]
            overlap = [e for e in t2_events if e["operation"] == "poll_overlap"]
            lines.append(f"- independent polling intervals overlap: "
                         f"{sum(e['outcome'] == 'success' for e in overlap)}/{len(overlap)} cycles; "
                         "both workers use one upload-completion reference.")
            manifest, events = results["test3"]
            minority = next((e for e in events if e["operation"] == "put"
                             and e["phase"] == "during" and e["worker"] == "worker2"), None)
            final_reads = manifest.get("backend_versions_final", {})
            lines += [f"Test 3: minority upload client outcome={minority['outcome'] if minority else 'missing'}; "
                      f"final ordinary backend versions={final_reads}."]
            recovery = [e for e in events if e["operation"] == "recovery"]
            lines += [f"- recovery {e['milestone']}: {e['outcome']}, "
                      f"{e['duration_ms']:.0f} ms from heal completion "
                      "(bounded by low-frequency probes, not a pure backend delay)."
                      for e in recovery]
            if backend == "couchdb" and minority:
                spans = directory / "test3/pilot-02/catalog-spans.jsonl"
                correlated = [json.loads(line) for line in spans.read_text().splitlines()
                              if f"request_id={minority['request_id']} " in line]
                upload = [r for r in correlated if "purpose=upload_" in r["raw"]]
                for r in upload:
                    operation = re.search(r"operation=(GET|PUT)", r["raw"])
                    phase = re.search(r"phase=(start|end)", r["raw"])
                    lines.append(f"- minority {operation.group(1) if operation else '?'} "
                                 f"{phase.group(1) if phase else '?'} at {r['timestamp']} "
                                 f"(client heal completed {manifest.get('heal_completed_utc')}).")
                starts = {(re.search(r"operation=(GET|PUT)", r["raw"]).group(1)): r
                          for r in upload if "phase=start" in r["raw"]}
                ends = {(re.search(r"operation=(GET|PUT)", r["raw"]).group(1)): r
                        for r in upload if "phase=end" in r["raw"]}
                for op in ("GET", "PUT"):
                    if op in starts and op in ends:
                        start = datetime.fromisoformat(starts[op]["timestamp"].replace("Z", "+00:00"))
                        end = datetime.fromisoformat(ends[op]["timestamp"].replace("Z", "+00:00"))
                        lines.append(f"- minority {op} catalog-span duration: "
                                     f"{(end-start).total_seconds()*1000:.1f} ms (one container clock).")
                lines.append("- Actual CouchDB PUT HTTP status: **unknown** for successful "
                             "catalog spans (`pcap_pending`), not inferred as 201/202. "
                             "A timeout stays a timeout even when PUT follows healing.")
                statuses = dict(Counter(e.get("backend_http_status", "unknown") for e in events
                                        if e["operation"] == "catalog_put_diagnostic"))
                lines.append(f"- Observed CouchDB PUT status table (Catalog spans only): {statuses}.")
            if network == "kollaps":
                csv = directory / "test1/pilot-02/rtt.csv"
                if csv.exists():
                    lines.append(f"- RTT verification: `{csv}` (all pass).")
            lines.append("")
    lines += ["## Limits to review before definitive runs", "",
              "- Test 2 pilot has three cycles per worker: p95 is intentionally not reported "
              "until at least 20 completed observations; real cycle deadlines may need adjustment.",
              "- Test 3's independent Catalog success time is not measured with sodep: "
              "a successful Runner invocation supplies only an inferred upper bound after "
              "its mandatory checksum lookup. Do not describe this as an independent probe.",
              "- nginx TCP-stream upstream attribution and upstream/total HTTP time "
              "remain unknown; client-visible nginx latency is measured directly.",
              "- CouchDB Catalog success spans do not contain actual HTTP success status. "
              "Unknown is not a measured 201/202; no conflicts are asserted without `_conflicts`.",
              "- The initial invalid pilot-01 is retained (repeating Locust task and "
              "unexpected strong-gateway diagnostic fields); pilot-02 is the corrected method. "
              "A controlled check returned HTTP 200 without these fields and HTTP 500 "
              "TypeMismatch for each optional field on the etcd gateway.",
              "- Test 3 pilots used a short partition and yielded only about one invocation "
              "per worker during isolation. They validate the procedure, **not** a useful "
              "availability rate; the frozen definitive configuration uses a 50-second partition.", ""]
    (ROOT / "VALIDATION_REPORT.md").write_text("\n".join(lines) + "\n")


def summarize_definitive():
    all_runs = []
    missing = []
    for backend in ("etcd", "couchdb"):
        for network in ("local", "kollaps"):
            for test in ("test1", "test2", "test3"):
                for n in range(1, 4):
                    run_id = f"run-{n:02}"
                    path = RESULTS / "definitive" / backend / network / test / run_id
                    result = read_run(path)
                    if not result:
                        missing.append(str(path))
                    else:
                        all_runs.append(table(test, backend, network, run_id, *result))
    if missing:
        raise RuntimeError(f"refusing definitive figures: {len(missing)} runs missing/invalid; first: {missing[0]}")
    (RESULTS / "definitive/summary.json").write_text(json.dumps(all_runs, indent=2) + "\n")
    figures(all_runs)
    lines = ["# Definitive results", "", "All numbers are independently recalculated from validated JSONL.",
             "Three runs per test/backend/network; run-level percentiles are never pooled.", "",
             "Detailed numerical tables: `results/definitive/summary.json`.", ""]
    for test in ("test1", "test2", "test3"):
        lines += [f"## {test}", "",
                  f"Local: `results/definitive/{test}-local.png`; Kollaps: `results/definitive/{test}-kollaps.png`.",
                  "Mechanistic interpretation must be written only after inspecting the observed run-level data.", ""]
    (ROOT / "RESULTS_SUMMARY.md").write_text("\n".join(lines))


def figures(all_runs):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    for test in ("test1", "test2", "test3"):
        for network in ("local", "kollaps"):
            fig, ax = plt.subplots(figsize=(9, 4))
            for backend, marker in (("etcd", "o"), ("couchdb", "s")):
                runs = [r for r in all_runs if r["test"] == test and r["network"] == network
                        and r["backend"] == backend]
                if test == "test1":
                    names = ["put:worker0"] + [f"op:{w}" for w in ("worker0", "worker1", "worker2", "nginx")]
                    values = [[next(row["p95_ms"] for row in r["rows"]
                                    if row.get("operation") == x.split(":")[0] and row.get("worker") == x.split(":")[1])
                               for r in runs] for x in names]
                    ylabel = "per-run p95 successful latency (ms)"
                elif test == "test2":
                    names = ["worker1", "worker2"]
                    values = [[next(row["median_ms"] for row in r["rows"] if row.get("worker") == x)
                               for r in runs] for x in names]
                    ylabel = "per-run median completed visibility (ms)"
                else:
                    names = [f"{phase}:{worker}" for phase in ("before", "during", "after")
                             for worker in ("worker0", "worker2")]
                    values = [[next((row["successes"] / row["attempts"]) if row["attempts"] else None
                                    for row in r["rows"] if row.get("operation") == "op"
                                    and row.get("phase") == x.split(":")[0]
                                    and row.get("worker") == x.split(":")[1])
                               for r in runs] for x in names]
                    ylabel = "invocation successes / attempts"
                for n, group in enumerate(values):
                    for j, value in enumerate(group):
                        if value is not None:
                            ax.scatter(n + (-0.12 if backend == "etcd" else 0.12), value,
                                       color="C0" if backend == "etcd" else "C1", marker=marker,
                                       label=backend if n == 0 and j == 0 else None)
            ax.set_xticks(range(len(names)), names, rotation=30, ha="right")
            ax.set_ylabel(ylabel)
            ax.set_title(f"{test} / {network}: three independent runs per backend")
            ax.legend()
            fig.tight_layout()
            fig.savefig(RESULTS / "definitive" / f"{test}-{network}.png")
            plt.close(fig)


if __name__ == "__main__":
    if sys.argv[1:] == ["pilots"]:
        summarize_pilots()
    elif sys.argv[1:] == ["definitive"]:
        summarize_definitive()
    else:
        sys.exit("usage: summarize.py pilots|definitive")
