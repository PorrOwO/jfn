#!/usr/bin/env python3
"""One Locust user, fixed counts and bounded pacing; no distributed workers."""
import json
import sys
import time
import uuid

from gevent import sleep
from gevent.event import Event
from locust import HttpUser, task
from locust.env import Environment
from locust.exception import StopUser

from common import code, require_runner_only, ssh, utc, version_of


def execute(run):
    p = run.config["test1"]
    done = Event()
    errors = []
    function = f"exp1_{run.id.replace('-', '_')}_{uuid.uuid4().hex[:6]}"
    start_utc = utc()

    class OneGenerator(HttpUser):
        host = f"http://{run.config['manager']}:8000"

        @task
        def experiment(self):
            try:
                # Locust records its own request counts; the run's JSONL is authoritative.
                for n in range(p["uploads"]):
                    name = f"{function}_{n}"
                    run.functions.add(name)
                    version = f"{run.id.replace('-', '_')}_{n}"
                    self.call("worker0", "put", name, {"name": name, "code": code(version)}, version)
                    sleep(1 / p["upload_rate_per_s"])
                # A warm-up is explicitly marked and excluded from steady-state p95.
                for worker in ("worker0", "worker1", "worker2", "nginx"):
                    self.call(worker, "op", function + "_0",
                              {"fn": function + "_0", "data": "x"}, phase="cold_start")
                    for _ in range(p["invocations_per_destination"]):
                        self.call(worker, "op", function + "_0",
                                  {"fn": function + "_0", "data": "x"}, phase="steady")
                        sleep(1 / p["invocation_rate_per_s"])
            except BaseException as exc:
                errors.append(repr(exc))
            finally:
                done.set()
            # Locust tasks normally repeat forever; stop THIS user after one
            # bounded pass, even if the request loop encountered an error.
            raise StopUser()

        def call(self, worker, operation, function_name, payload, expected=None, phase="steady"):
            host = run.config["manager"] if worker == "nginx" else run.config["workers"][int(worker[-1])]
            rid = uuid.uuid4().hex
            start = time.monotonic_ns()
            status, body, error = None, None, None
            try:
                request_payload = dict(payload)
                if run.backend == "couchdb":
                    request_payload["request_id"] = rid
                    if operation == "put" and expected:
                        request_payload["version"] = expected
                with self.client.post(f"http://{host}:8000/{operation}",
                                      json=request_payload,
                                      name=f"{operation}/{worker}", catch_response=True,
                                      timeout=p["request_timeout_s"]) as res:
                    status = res.status_code or None
                    try:
                        body = res.json()
                    except ValueError:
                        body = None
                    if status == 200 and isinstance(body, dict) and body.get("error") is False:
                        outcome = "success"
                        res.success()
                    else:
                        error = "client_timeout" if status is None and "timed out" in res.text.lower() else (
                            "http_error" if status and status != 200 else "application_error")
                        outcome = "timeout" if error == "client_timeout" else "error"
                        res.failure(error)
            except Exception as exc:
                outcome, error = "error", type(exc).__name__
            end = time.monotonic_ns()
            run.event(operation, worker, function_name, expected,
                      version_of(body) if body else None, start, end, outcome, status,
                      error, phase, request_id=rid, nginx_upstream="unknown" if worker == "nginx" else None,
                      message=str(body.get("data", ""))[:180] if isinstance(body, dict) else
                      (res.text[:180] if "res" in locals() else None))

    require_runner_only(run)
    env = Environment(user_classes=[OneGenerator])
    env.create_local_runner()
    env.runner.start(1, spawn_rate=1)
    # Not a request deadline: only an infrastructure guard against a stuck Locust process.
    limit = (p["uploads"] / p["upload_rate_per_s"] +
             4 * p["invocations_per_destination"] / p["invocation_rate_per_s"] +
             (p["uploads"] + 4 * p["invocations_per_destination"] + 4)
             * p["request_timeout_s"] + 60)
    completed = done.wait(timeout=limit)
    env.runner.quit()
    require_runner_only(run)
    if not completed or errors:
        raise RuntimeError(f"Locust generator failed: completed={completed}, errors={errors}")
    run.manifest["backend_path"] = ("CouchDB: GET document _rev, then PUT document"
                                    if run.backend == "couchdb"
                                    else "etcd: one txn with code+checksum request_put")
    if run.backend == "couchdb":
        # Existing low-volume application spans, not a packet capture. They
        # have start/end markers but not reliable sub-second cross-host clocks.
        with (run.path / "catalog-spans.jsonl").open("x") as dest:
            for i, host in enumerate(run.config["workers"]):
                try:
                    logs = ssh(host, f"sudo docker logs --timestamps --since {start_utc} jfn-catalog-1 2>&1")
                except Exception as exc:
                    run.event("catalog_log", f"worker{i}", outcome="unknown",
                              error=type(exc).__name__, phase="diagnostic")
                    continue
                for line in logs.splitlines():
                    if "JFN_CATALOG_SPAN" in line and f"function={function}_" in line:
                        dest.write(json.dumps({"worker": f"worker{i}", "raw": line}) + "\n")


if __name__ == "__main__":
    from run import run_one
    sys.exit(run_one("test1", execute))
