#!/usr/bin/env python3
"""One NEW Test 3 run with passive, restricted worker-side CouchDB HTTP capture.

Diagnostic runs retain the frozen definitive workload and never replace the
previously selected analysis runs. PCAP includes HTTP Basic Auth: do not publish.
"""
import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from run import LAB, ROOT, prepare, stop_lab

SSH = ["ssh", "-i", str(Path.home() / ".ssh/jfn_lab"), "-o", "BatchMode=yes",
       "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
       "-o", "LogLevel=ERROR"]
FILTER = "tcp port 5984 and (host 192.168.130.30 or host 192.168.130.31 or host 192.168.130.32)"


def remote(host, command, timeout=30):
    return subprocess.run(SSH + [f"debian@{host}", command],
                          capture_output=True, check=True, timeout=timeout)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--network", choices=("local", "kollaps"), required=True)
    args = parser.parse_args()
    network = args.network
    run_id = f"diag-http-{network}-01"
    folder = ROOT / "results/definitive/couchdb" / network
    folder.mkdir(parents=True, exist_ok=True)
    run = folder / "test3" / run_id
    if run.exists():
        raise FileExistsError(run)
    hosts = {"worker0": "192.168.130.20", "worker2": "192.168.130.22"}
    files = {worker: f"/tmp/jfn-{run_id}-{worker}.pcap" for worker in hosts}
    started = set()
    deployed = False
    result = None
    capture_errors = []
    try:
        prepare("couchdb", network, folder / f"deployment-{run_id}.log")
        deployed = True
        for worker, host in hosts.items():
            path = files[worker]
            pid = path + ".pid"
            command = (
                f"test ! -e {shlex.quote(path)} && test ! -e {shlex.quote(pid)} && "
                "sudo sh -c " + shlex.quote(
                    "umask 077; nohup tcpdump -i ens3 -n -s 0 -U -w "
                    f"{path} {shlex.quote(FILTER)} > {path}.log 2>&1 < /dev/null & echo $! > {pid}"
                )
            )
            remote(host, command)
            remote(host, f"sudo kill -0 $(sudo cat {shlex.quote(pid)})")
            started.add(worker)
        print(f"Capture active on {', '.join(sorted(started))}; starting {run_id}", flush=True)
        result = subprocess.run(
            [sys.executable, str(ROOT / "test3_partition.py"),
             "--backend", "couchdb", "--network", network, "--run-id", run_id],
            cwd=ROOT, timeout=600)
        print(f"{run_id} test exit={result.returncode}", flush=True)
    finally:
        for worker in sorted(started):
            host = hosts[worker]
            path = files[worker]
            pid = path + ".pid"
            try:
                remote(host, f"sudo kill -INT $(sudo cat {shlex.quote(pid)}) || true")
                # tcpdump flushes the PCAP index and counters when sent SIGINT.
                remote(host, f"for i in 1 2 3 4 5; do sudo kill -0 $(sudo cat {shlex.quote(pid)}) "
                             "2>/dev/null || exit 0; sleep 1; done; exit 0", timeout=15)
                output = remote(host, f"sudo cat {shlex.quote(path)}", timeout=120).stdout
                location = run if run.is_dir() else folder
                destination = location / f"{worker}-couchdb-http.pcap"
                if destination.exists():
                    raise FileExistsError(destination)
                fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(output)
                print(f"{destination}: {len(output)} bytes; SHA256 {hashlib.sha256(output).hexdigest()}",
                      flush=True)
            except Exception as exc:
                print(f"CAPTURE_ERROR {worker}: {exc}", file=sys.stderr, flush=True)
                capture_errors.append(str(exc))
        try:
            if deployed and network == "kollaps":
                with (folder / f"kollaps-stop-{run_id}.log").open("x") as stream:
                    subprocess.run([str(LAB / "scale.sh"), "--backend", "couchdb", "3"],
                                   cwd=LAB, stdout=stream, stderr=subprocess.STDOUT,
                                   check=True, timeout=900)
        finally:
            stop_lab()
    if capture_errors:
        raise RuntimeError(f"capture failed: {capture_errors}")
    if result is None:
        raise RuntimeError("no diagnostic test result")
    if result.returncode:
        raise SystemExit(f"diagnostic run failed: {run_id}")
    (run / "capture-provenance.json").write_text(json.dumps({
        "network": network, "run": run_id, "capture_interface": "ens3",
        "capture_filter": FILTER, "workers": hosts,
        "warning": "Raw PCAP contains HTTP Basic Auth. Keep mode 0600; never publish unredacted.",
        "analysis_role": "separate diagnostic, not part of selected 36 runs",
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
