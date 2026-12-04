#!/usr/bin/env python3
"""One 2+1 partition, two uploads maximum, bounded polling and explicit healing."""
import atexit
import base64
import json
import re
import shlex
import signal
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import requests

from common import LAB, code, require_runner_only, ssh, utc, version_of

CHAIN = "JFNEXP"


def firewall(host, action, peers):
    if action == "apply":
        script = ["set -eu", f"sudo -n iptables -N {CHAIN}"]
        # Preserve Kollaps control TCP/UDP 7073 and TCP 8080/8081. Restrict
        # DATA-plane drops to member2 versus members0,1 on every netfilter path.
        for port in (7073, 8080, 8081):
            for direction in ("--dport", "--sport"):
                script.append(f"sudo -n iptables -A {CHAIN} -p tcp {direction} {port} -j RETURN")
        for direction in ("--dport", "--sport"):
            script.append(f"sudo -n iptables -A {CHAIN} -p udp {direction} 7073 -j RETURN")
        for peer in peers:
            for address in ("-s", "-d"):
                script.append(f"sudo -n iptables -A {CHAIN} {address} {peer} -j DROP")
        for chain in ("INPUT", "OUTPUT", "FORWARD"):
            script.append(f"sudo -n iptables -I {chain} 1 -j {CHAIN}")
    else:
        script = ["set +e"]
        for chain in ("INPUT", "OUTPUT", "FORWARD"):
            script.append(f"while sudo -n iptables -D {chain} -j {CHAIN} 2>/dev/null; do :; done")
        script += [f"sudo -n iptables -F {CHAIN} 2>/dev/null",
                   f"sudo -n iptables -X {CHAIN} 2>/dev/null", "exit 0"]
    return ssh(host, "\n".join(script), timeout=25)


def ping(source, target):
    try:
        ssh(source, f"ping -n -q -c 1 -W 2 {shlex.quote(target)} >/dev/null", timeout=7)
        return True
    except Exception:
        return False


def backend_reads(run, function, phase):
    """Ordinary per-member reads; an HTTP 200 is not a Catalog acknowledgement."""
    versions = {}
    for i, member in enumerate(run.config["members"]):
        started = time.monotonic_ns()
        observed, revision, conflicts, status, error = None, None, [], None, None
        try:
            if run.backend == "couchdb":
                env = (LAB / "swarm/generated/cluster.env").read_text()
                user = re.search(r'^COUCHDB_USER="([^"]+)"', env, re.M).group(1)
                password = re.search(r'^COUCHDB_PASSWORD="([^"]+)"', env, re.M).group(1)
                res = requests.get(f"http://{member}:5984/jfn_functions/{quote(function)}",
                                   params={"conflicts": "true"}, auth=(user, password), timeout=3)
                status = res.status_code
                data = res.json()
                revision, conflicts = data.get("_rev"), data.get("_conflicts", [])
                if data.get("code"):
                    observed = version_of(base64.b64decode(data["code"]).decode())
            else:
                key = base64.b64encode(f"/functions/{function}/code".encode()).decode()
                res = requests.post(f"http://{member}:2379/v3/kv/range",
                                    json={"key": key}, timeout=3)
                status = res.status_code
                kvs = res.json().get("kvs", [])
                if kvs:
                    observed = version_of(base64.b64decode(kvs[0]["value"]).decode())
                    revision = kvs[0].get("mod_revision")
            if status != 200:
                error = "backend_http_error"
        except (requests.RequestException, ValueError, KeyError, UnicodeError) as exc:
            error = type(exc).__name__
        versions[f"member{i}"] = observed
        run.event("backend_read", f"member{i}", function, observed=observed, start_ns=started,
                  outcome="success" if status == 200 and not error else "error",
                  http_status=status, error=error, phase=phase, revision=revision, conflicts=conflicts)
    return versions


def collect_catalog_spans(run, function, start_utc, heal_utc):
    """Use existing request-correlated Catalog logs; never relabel pcap_pending as 201."""
    if run.backend != "couchdb":
        return
    path = run.path / "catalog-spans.jsonl"
    with path.open("x") as output:
        for i, host in enumerate(run.config["workers"]):
            try:
                logs = ssh(host, f"sudo docker logs --timestamps --since {shlex.quote(start_utc)} jfn-catalog-1 2>&1",
                           timeout=15)
            except Exception as exc:
                run.event("catalog_log", f"worker{i}", function, outcome="unknown",
                          error=type(exc).__name__, phase="diagnostic")
                continue
            for line in logs.splitlines():
                if "JFN_CATALOG_SPAN" not in line or f"function={function} " not in line:
                    continue
                timestamp, _, fields = line.partition("JFN_CATALOG_SPAN ")
                record = {"worker": f"worker{i}", "timestamp": timestamp.split()[0],
                          "raw": fields, "phase_by_utc": "after_heal" if timestamp[:19] >= heal_utc[:19] else "before_heal",
                          "clock_caveat": "VM/client UTC alignment not independently measured"}
                output.write(json.dumps(record) + "\n")
                # Only a response's actual status can justify 201/202. Existing
                # success span emits pcap_pending, meaning HTTP status UNKNOWN.
                if "operation=PUT" in fields and "phase=end" in fields:
                    status = re.search(r"http_status=(\S+)", fields)
                    reported = status.group(1) if status else "unknown"
                    run.event("catalog_put_diagnostic", f"worker{i}", function,
                              outcome="unknown" if reported == "pcap_pending" else "observed",
                              phase=record["phase_by_utc"],
                              backend_http_status=reported if reported != "pcap_pending" else "unknown",
                              raw_span=fields[:350])


def execute(run):
    require_runner_only(run)
    p = run.config["test3"]
    member = run.config["members"]
    function = f"exp3_{run.id.replace('-', '_')}_{uuid.uuid4().hex[:6]}"
    run.functions.add(function)
    versions = {phase: f"{phase}_{uuid.uuid4().hex[:6]}"
                for phase in ("baseline", "majority", "minority")}
    start_utc = utc()
    applied = False
    healed = False

    def heal():
        nonlocal applied, healed
        if applied:
            firewall(member[2], "heal", member[:2])
            applied = False
            healed = True
            stamp = time.monotonic_ns()
            run.manifest["heal_completed_ns"] = stamp
            run.manifest["heal_completed_utc"] = utc()
            run.event("heal", "member2", function, start_ns=stamp, end_ns=stamp,
                      outcome="success", phase="after")
            return stamp
        return time.monotonic_ns()

    def _on_signal(signum, _frame):
        heal()
        raise KeyboardInterrupt(f"signal {signum}")

    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    for sig in previous:
        signal.signal(sig, _on_signal)
    try:
        initial = run.request("worker0", "put", function,
                              {"name": function, "code": code(versions["baseline"])},
                              versions["baseline"], phase="before")
        if initial["outcome"] != "success":
            raise RuntimeError("baseline upload failed")
        baseline_end = time.monotonic() + p["baseline_s"]
        while time.monotonic() < baseline_end:
            for worker in ("worker0", "worker1", "worker2"):
                run.request(worker, "op", function, {"fn": function, "data": ""},
                            versions["baseline"], phase="before")
            time.sleep(p["interval_s"])
        if not all(ping(member[2], other) for other in member[:2]):
            raise RuntimeError("members not connected before partition")
        # A pre-existing chain is somebody else's unfinished run: fail rather
        # than silently flushing rules or assuming an existing partition.
        try:
            ssh(member[2], f"sudo -n iptables -S {CHAIN} >/dev/null")
        except Exception:
            pass
        else:
            raise RuntimeError(f"firewall chain {CHAIN} already exists; heal explicitly")
        applied = True  # make cleanup possible even when apply fails midway
        firewall(member[2], "apply", member[:2])
        partition_start = time.monotonic_ns()
        run.manifest["partition_started_utc"] = utc()
        verified = (not ping(member[2], member[0]) and not ping(member[2], member[1])
                    and ping(member[0], member[1]) and ping(run.config["workers"][2], member[2])
                    and all(ping(run.config["manager"], w) for w in run.config["workers"]))
        run.event("partition_verify", "member2", function, start_ns=partition_start,
                  outcome="success" if verified else "error", phase="during",
                  peers_isolated=verified)
        if not verified:
            raise RuntimeError("2+1 partition verification failed")
        # Exactly one majority and one minority attempt; both clients have
        # bounded timeouts. Backend activity may continue after their timeout.
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(run.request, worker, "put", function,
                            {"name": function, "code": code(versions[side])},
                            versions[side], "during", p["request_timeout_s"])
                for worker, side in (("worker0", "majority"), ("worker2", "minority"))
            ]
            for future in futures:
                future.result()
        until = partition_start / 1e9 + p["partition_s"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            while time.monotonic() < until:
                tick = time.monotonic()
                futures = [pool.submit(run.request, f"worker{i}", "op", function,
                                       {"fn": function, "data": ""}, None, "during",
                                       p["request_timeout_s"]) for i in range(3)]
                for future in futures:
                    future.result()
                time.sleep(max(0, p["interval_s"] - (time.monotonic() - tick)))
        healed_at = heal()
        if not all(ping(member[2], other) for other in member[:2]):
            raise RuntimeError("member connectivity not restored after healing")
        run.event("heal_verify", "member2", function, outcome="success", phase="after")
        first_catalog, first_invoke, first_matching = None, None, None
        deadline = time.monotonic() + p["recovery_s"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            while time.monotonic() < deadline:
                tick = time.monotonic()
                read_versions = backend_reads(run, function, "after")
                resulting = (next(iter(read_versions.values())) if len(set(read_versions.values())) == 1
                             and all(read_versions.values()) else None)
                futures = [pool.submit(run.request, f"worker{i}", "op", function,
                                       {"fn": function, "data": ""}, None, "after",
                                       p["request_timeout_s"]) for i in range(3)]
                for future in futures:
                    event = future.result()
                    if event["outcome"] == "success":
                        first_invoke = first_invoke or event["end_ns"]
                        # The Runner calls hash@Catalog before executing code:
                        # this is an INFERRED bound, not an independent Catalog probe.
                        first_catalog = first_catalog or event["end_ns"]
                        if resulting and event["observed_version"] == resulting:
                            first_matching = first_matching or event["end_ns"]
                time.sleep(max(0, p["backend_probe_interval_s"] - (time.monotonic() - tick)))
        final_versions = backend_reads(run, function, "final")
        run.manifest["backend_versions_final"] = final_versions
        for name, value in (("catalog_access_inferred", first_catalog),
                            ("invocation", first_invoke), ("known_version_invocation", first_matching)):
            run.event("recovery", None, function, start_ns=healed_at, end_ns=value or time.monotonic_ns(),
                      outcome="success" if value else "censored", phase="after",
                      error=None if value else "not_observed_within_deadline",
                      resolution_s=p["backend_probe_interval_s"], milestone=name,
                      inference="Catalog access bounded by successful Runner invocation" if name == "catalog_access_inferred" else None)
        collect_catalog_spans(run, function, start_utc, run.manifest["heal_completed_utc"])
        run.manifest["submitted_versions"] = versions
        run.manifest["catalog_access_caveat"] = "Runner hash lookup is verified in source; no independent sodep probe"
        require_runner_only(run)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if applied:
            try:
                heal()
            except Exception as exc:
                run.manifest["heal_error"] = repr(exc)
                raise


if __name__ == "__main__":
    from run import run_one
    sys.exit(run_one("test3", execute))
