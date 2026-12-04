"""Small shared recording and validation helpers; all timestamps are client-side."""
import json
import re
import statistics
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
LAB = REPO / "terraform-deploy/jfn-lab"
VERSION = re.compile(r"version:([a-zA-Z0-9_-]+)")


def utc():
    return datetime.now(timezone.utc).isoformat()


def load_config(pilot=False):
    conf = json.loads((ROOT / "config.json").read_text())
    if pilot:
        for key, values in conf["pilot"].items():
            conf[key].update(values)
    return conf


def code(version):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", version):
        raise ValueError("unsafe version")
    return f'''type Req {{ data?: string }}
type Res {{ data: string }}
interface API {{ RequestResponse: fn( Req )( Res ) }}
service ExperimentalFunction {{
  execution: concurrent
  inputPort Input {{ location: "local" protocol: sodep interfaces: API }}
  main {{ fn( request )( response ) {{ response.data = "version:{version}" }} }}
}}
'''


def version_of(value):
    match = VERSION.search(json.dumps(value))
    return match.group(1) if match else None


def percentile(values, p):
    values = sorted(values)
    if not values:
        return None
    rank = (len(values) - 1) * p / 100
    lo = int(rank)
    return values[lo] + (values[min(lo + 1, len(values) - 1)] - values[lo]) * (rank - lo)


def ssh(host, script, timeout=15):
    return subprocess.run(
        ["ssh", "-i", str(Path.home() / ".ssh/jfn_lab"), "-o", "BatchMode=yes",
         "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
         "-o", "LogLevel=ERROR", f"debian@{host}", script],
        capture_output=True, text=True, timeout=timeout, check=True,
    ).stdout


class Run:
    def __init__(self, test, backend, network, run_id, config, pilot):
        if backend not in ("etcd", "couchdb") or network not in ("local", "kollaps"):
            raise ValueError("unknown backend/network")
        self.test, self.backend, self.network = test, backend, network
        self.id = run_id
        self.config = config
        self.pilot = pilot
        self.path = ROOT / "results" / ("pilot" if pilot else "definitive") / backend / network / test / run_id
        if self.path.exists():
            raise FileExistsError(f"refusing to overwrite {self.path}")
        self.path.mkdir(parents=True)
        self.lock = threading.Lock()
        self.events = (self.path / "events.jsonl").open("x", buffering=1)
        self.status = "incomplete"
        self.functions = set()
        self.start_mono = time.monotonic_ns()
        self.manifest = {
            "test": test, "run": run_id, "backend": backend, "network": network,
            "pilot": pilot, "started_utc": utc(), "parameters": config,
            "client_location": "physical Fedora host, outside Kollaps topology",
            "nginx_location": "manager 192.168.130.10, Europe when Kollaps active",
            "layout": "3 workers; worker i pinned to member i; no fallback",
            "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip(),
            "source_commits": {
                name: commit
                for name, commit in (
                    line.split() for line in
                    (REPO / "sources/SOURCE_COMMITS").read_text().splitlines()
                )
            },
            "image_ids": {}, "resources": {},
        }
        try:
            tag_args = [f"jfn/{name}:{tag}" for tag in ("eventual", "strong")
                        for name in ("function_catalog", "provisioner", "gateway", "runner", "singleton")]
            for worker in config["workers"]:
                self.manifest["resources"][worker] = ssh(
                    worker, "nproc; head -n1 /proc/stat; free -m | head -n 2; df -h / | tail -n 1")
                images = ssh(worker, "sudo docker image inspect " + " ".join(tag_args) +
                             " --format '{{json .RepoTags}} {{.Id}}'")
                self.manifest["image_ids"][worker] = {
                    tag: line.rsplit(" ", 1)[1]
                    for line in images.splitlines()
                    for tag in json.loads(line.rsplit(" ", 1)[0])
                    if tag in tag_args
                }
            self.manifest["resources"]["manager"] = ssh(
                config["manager"], "nproc; head -n1 /proc/stat; free -m | head -n 2")
            store_image = ("quay.io/coreos/etcd:v3.5.9" if backend == "etcd"
                           else "couchdb@sha256:0ba6b4b8dd823232185fa2c7de04634b925be62f97c9b7cbece7dd9119470e17")
            self.manifest["store_images"] = {
                member: ssh(member, f"sudo docker image inspect '{store_image}' --format '{{{{.Id}}}}'").strip()
                for member in config["members"]
            }
            self.manifest["vm_allocations"] = {
                name: subprocess.check_output(
                    ["virsh", "-c", "qemu:///system", "dominfo", name], text=True)
                for name in ("jfn-manager", "jfn-worker-0", "jfn-worker-1",
                             "jfn-worker-2", "jfn-member-0", "jfn-member-1", "jfn-member-2")
            }
            if network == "kollaps":
                subprocess.run([str(LAB / "kollaps/verify_regional_wan.sh"),
                                str(self.path / "rtt.csv")], check=True,
                               stdout=(self.path / "rtt-check.log").open("w"),
                               stderr=subprocess.STDOUT)
                self.manifest["rtt_verification"] = (self.path / "rtt.csv").read_text()
        except Exception as exc:
            self.manifest["preflight_error"] = str(exc)
            self.finish("infrastructure_failed")
            raise
        self._write_manifest()

    def _write_manifest(self):
        (self.path / "manifest.json").write_text(json.dumps(self.manifest, indent=2, sort_keys=True) + "\n")

    def event(self, operation, worker=None, function=None, expected=None, observed=None,
              start_ns=None, end_ns=None, outcome="unknown", http_status=None,
              error=None, phase=None, **extra):
        end_ns = end_ns or time.monotonic_ns()
        row = dict(test=self.test, run=self.id, backend=self.backend, network=self.network,
                   worker=worker, operation=operation, function=function, expected_version=expected,
                   observed_version=observed, start_ns=start_ns, end_ns=end_ns,
                   duration_ms=(end_ns - start_ns) / 1e6 if start_ns is not None else None,
                   utc=utc(), outcome=outcome, http_status=http_status,
                   error_class=error, phase=phase, **extra)
        with self.lock:
            self.events.write(json.dumps(row, sort_keys=True) + "\n")
        return row

    def request(self, worker, operation, function, payload, expected=None, phase=None,
                timeout=None, request_id=None, **extra):
        host = self.config["manager"] if worker == "nginx" else self.config["workers"][int(worker[-1])]
        request_id = request_id or uuid.uuid4().hex
        payload = dict(payload)
        # Only the CouchDB branch declares these optional diagnostic fields.
        # The strong-consistency gateway rejects extras with HTTP 500.
        if self.backend == "couchdb":
            payload["request_id"] = request_id
            if expected and operation == "put":
                payload["version"] = expected
        started = time.monotonic_ns()
        status, body, error = None, None, None
        try:
            res = requests.post(f"http://{host}:8000/{operation}", json=payload,
                                timeout=timeout or self.config[self.test]["request_timeout_s"])
            status = res.status_code
            body = res.json()
            if status != 200 or not isinstance(body, dict) or body.get("error") is not False:
                error = "application_error" if status == 200 else "http_error"
            outcome = "success" if error is None else "error"
        except requests.Timeout:
            outcome, error = "timeout", "client_timeout"
        except (requests.RequestException, ValueError) as exc:
            outcome, error = "error", type(exc).__name__
        ended = time.monotonic_ns()
        row = self.event(operation, worker, function, expected, version_of(body) if body else None,
                         started, ended, outcome, status, error, phase, request_id=request_id,
                         message=str(body.get("data", ""))[:180] if isinstance(body, dict) else None,
                         **extra)
        return row

    def cleanup(self):
        for name in sorted(self.functions):
            try:
                self.request("worker0", "remove", name, {"name": name}, phase="cleanup", timeout=8)
            except Exception as exc:
                self.event("remove", "worker0", name, outcome="unknown", error=type(exc).__name__, phase="cleanup")

    def finish(self, status):
        self.status = status
        self.manifest["finished_utc"] = utc()
        self.manifest["status"] = status
        try:
            for worker in self.config["workers"]:
                self.manifest.setdefault("resources_after", {})[worker] = ssh(
                    worker, "head -n1 /proc/stat; free -m | head -n 2; uptime")
            self.manifest.setdefault("resources_after", {})["manager"] = ssh(
                self.config["manager"], "head -n1 /proc/stat; free -m | head -n 2; uptime")
        except Exception as exc:
            self.manifest["resource_snapshot_error"] = str(exc)
        self._write_manifest()
        self.events.close()


def require_runner_only(run):
    for i, host in enumerate(run.config["workers"]):
        names = ssh(host, "sudo docker ps --format '{{.Names}}'").splitlines()
        singleton = [name for name in names if "singleton" in name.lower()]
        if singleton:
            run.event("singleton_guard", f"worker{i}", outcome="error", error="singleton_present",
                      phase="preflight", names=singleton)
            raise RuntimeError(f"Singleton on worker{i}: {singleton}")
        env = ssh(host, "sudo docker inspect jfn-provisioner-1 --format '{{range .Config.Env}}{{println .}}{{end}}'")
        if "CALLS_FOR_PROMOTION=1000000" not in env or "CALLS_PER_RUNNER=1000000" not in env:
            raise RuntimeError(f"runner-only deployment not active on worker{i}")
