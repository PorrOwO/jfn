#!/usr/bin/env python3
"""Exercise PUT, OP and REMOVE on different workers (with or without Kollaps)."""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

if len(sys.argv) != 2 or sys.argv[1] not in ("couchdb", "etcd"):
    sys.exit("usage: ./smoke-test.py couchdb|etcd")
backend = sys.argv[1]
lab = Path(__file__).resolve().parent
running = subprocess.check_output(["tofu", "output", "-raw", "backend"], cwd=lab, text=True).strip()
if running != backend:
    sys.exit(f"expected {backend}, deployed {running}")
workers = json.loads(subprocess.check_output(["tofu", "output", "-json", "worker_ips"], cwd=lab))
if len(workers) != 3:
    sys.exit("smoke test requires exactly three workers")
hosts = [workers[f"jfn-worker-{i}"] for i in range(3)]
manager = subprocess.check_output(["tofu", "output", "-raw", "manager_ip"], cwd=lab, text=True).strip()
name = "smoke_" + uuid.uuid4().hex[:12]
code = (lab / f"../../sources/{backend}/functions/hello.ol").resolve().read_text()


def call(host, path, body):
    request = urllib.request.Request(
        f"http://{host}:8000/{path}",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def success(host, path, body):
    status, result = call(host, path, body)
    if status != 200 or result.get("error") is True:
        raise RuntimeError(f"{host} /{path}: HTTP {status}, {result}")
    return result


uploaded = False
try:
    print(f"{backend}: upload {name} via worker0 ({hosts[0]})", flush=True)
    success(hosts[0], "put", {"name": name, "code": code})
    uploaded = True
    for i, host in enumerate([*hosts, manager]):
        label = f"worker{i}" if i < 3 else "manager proxy"
        for attempt in range(30):
            try:
                result = success(host, "op", {"fn": name, "data": "world"})
                if "Hello world!" in json.dumps(result):
                    break
            except (RuntimeError, urllib.error.URLError):
                pass
            time.sleep(2)
        else:
            raise RuntimeError(f"{label} did not invoke the shared function")
        print(f"{label}: invocation succeeded", flush=True)
finally:
    if uploaded:
        print(f"remove {name} via worker2 ({hosts[2]})", flush=True)
        success(hosts[2], "remove", {"name": name})

for i, host in enumerate([*hosts, manager]):
    label = f"worker{i}" if i < 3 else "manager proxy"
    for attempt in range(30):
        try:
            status, result = call(host, "op", {"fn": name, "data": "world"})
            if status != 200 or result.get("error") is True:
                break
        except urllib.error.URLError:
            pass
        time.sleep(2)
    else:
        raise RuntimeError(f"{label} still invokes removed function")
    print(f"{label}: removal visible", flush=True)
print(f"{backend}: smoke test passed")
