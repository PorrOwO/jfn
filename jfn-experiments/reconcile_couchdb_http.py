#!/usr/bin/env python3
"""Reconcile original Test 3 Catalog PUT spans with retained CouchDB access logs.

Creates separate derived evidence; never changes the original run directories.
"""
import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from common import ROOT

BASE = ROOT / "results/definitive/couchdb"
EVIDENCE = BASE / "http-access-evidence"
ACCESS = re.compile(
    r"(?P<timestamp>\S+) \[notice\] \S+ couchdb@\S+ <\S+> (?P<server_request>\S+) "
    r"(?P<target>\S+) (?P<source>\S+) admin (?P<method>GET|PUT) "
    r"//jfn_functions/(?P<function>\S+) (?P<status>[1-5]\d\d) \S+")


def timestamp(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def fields(raw):
    return dict(re.findall(r"(\w+)=([^\s]+)", raw))


def main():
    access = []
    sources = {}
    for member in range(3):
        path = EVIDENCE / f"member{member}-test3-access.jsonl"
        sources[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
        for line in path.read_text().splitlines():
            item = json.loads(line)
            match = ACCESS.search(item["raw"])
            if match:
                access.append({**item, **match.groupdict()})

    spans = []
    for network in ("local", "kollaps"):
        for n in range(1, 4):
            run = BASE / network / "test3" / f"run-{n:02}"
            path = run / "catalog-spans.jsonl"
            sources[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
            starts = {}
            for line in path.read_text().splitlines():
                item = json.loads(line)
                data = fields(item["raw"])
                if data.get("operation") != "PUT" or data.get("purpose") != "upload_code":
                    continue
                key = (data.get("request_id"), data.get("attempt"))
                if data.get("phase") == "start":
                    starts[key] = (item, data)
                elif data.get("phase") == "end":
                    initial = starts.get(key)
                    if not initial:
                        raise RuntimeError(f"unpaired PUT end: {run} {key}")
                    spans.append({
                        "run": f"{network}/test3/run-{n:02}",
                        "request_id": key[0], "attempt": key[1],
                        "function": data["function"],
                        "version": data["version"],
                        "member": f"member{int(data['backend_member'].split(':')[1].split('.')[-1]) - 30}",
                        "source": f"192.168.130.{20 + int(item['worker'][-1])}",
                        "start": initial[0]["timestamp"],
                        "end": item["timestamp"],
                        "catalog_end_raw": item["raw"],
                    })
    if len(spans) != 15:
        raise RuntimeError(f"expected 15 recorded Test 3 PUT spans; found {len(spans)}")

    rows = []
    for span in spans:
        group = [a for a in access if a["method"] == "PUT"
                 and a["function"] == span["function"] and a["member"] == span["member"]
                 and a["source"] == span["source"]]
        peers = [p for p in spans if p["function"] == span["function"]
                 and p["member"] == span["member"] and p["source"] == span["source"]]
        # A match must be one-to-one within the same document, receiving member
        # and source worker. Time is a secondary cross-check, not the sole key.
        candidates = [a for a in group
                      if abs((timestamp(a["timestamp"]) - timestamp(span["end"])).total_seconds()) < 2]
        same_access = [p for p in peers for a in candidates
                       if abs((timestamp(a["timestamp"]) - timestamp(p["end"])).total_seconds()) < 2]
        matched = len(group) == len(peers) and len(candidates) == 1 and len(same_access) == 1
        row = dict(span, correlation="unique" if matched else "unknown",
                   candidate_count=len(candidates),
                   group_access_count=len(group), group_span_count=len(peers),
                   http_status=int(candidates[0]["status"]) if matched else None)
        if matched:
            a = candidates[0]
            row.update(access_timestamp=a["timestamp"],
                       access_container_id=a["container_id"],
                       access_server_request_id=a["server_request"],
                       access_raw=a["raw"],
                       delta_access_to_catalog_end_ms=round(
                           (timestamp(a["timestamp"]) - timestamp(span["end"])).total_seconds() * 1000, 3))
        rows.append(row)
    if len({(r["run"], r["request_id"], r["attempt"]) for r in rows}) != len(rows):
        raise RuntimeError("duplicate Catalog span identity")
    output = {"method": "Read-only historical Docker CouchDB HTTP access logs. "
                        "Unique document name, receiving member, source worker, "
                        "PUT sequence and near-contemporaneous timestamps required. "
                        "CouchDB server-side status, not proof the client received a reply. "
                        "Cross-VM UTC alignment was not independently measured.",
              "source_sha256": sources,
              "statuses": dict(Counter(str(row["http_status"]) if row["http_status"] else "unknown"
                                       for row in rows)), "rows": rows}
    out = EVIDENCE / "put-status-reconciliation.json"
    if out.exists():
        raise FileExistsError(out)
    out.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n")
    print(out, output["statuses"])


if __name__ == "__main__":
    main()
