#!/usr/bin/env python3
"""Pilot orchestration; tests themselves remain independently executable."""
import argparse
import subprocess
import sys
import time

from common import LAB, ROOT, Run, load_config, require_runner_only, ssh

TESTS = ("test1", "test2", "test3")
VMS = ("jfn-manager", "jfn-worker-0", "jfn-worker-1", "jfn-worker-2",
       "jfn-member-0", "jfn-member-1", "jfn-member-2")


def run_one(test, execute):
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=("etcd", "couchdb"), required=True)
    parser.add_argument("--network", choices=("local", "kollaps"), required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--pilot", action="store_true")
    args = parser.parse_args()
    config = load_config(args.pilot)
    run = Run(test, args.backend, args.network, args.run_id, config, args.pilot)
    state = "failed"
    try:
        require_runner_only(run)
        execute(run)
        state = "completed"
    except Exception as exc:
        run.event("run_failure", outcome="error", error=type(exc).__name__,
                  phase="infrastructure" if test != "test3" else "unknown",
                  message=str(exc)[:250])
        print(f"{test} failed; partial events preserved in {run.path}: {exc}", file=sys.stderr)
    finally:
        if test != "test3" or not run.manifest.get("heal_error"):
            run.cleanup()
        try:
            require_runner_only(run)
        except Exception as exc:
            state = "failed"
            run.event("singleton_guard", outcome="error", error=type(exc).__name__,
                      phase="postflight")
        run.finish(state)
    if state == "completed":
        from validate import validate_run
        if not validate_run(run.path):
            return 1
    return 0 if state == "completed" else 1


def libvirt_state(vm):
    return subprocess.check_output(["virsh", "-c", "qemu:///system", "domstate", vm],
                                   text=True).strip()


def start_manager():
    if libvirt_state(VMS[0]) == "shut off":
        subprocess.run(["virsh", "-c", "qemu:///system", "start", VMS[0]], check=True)
    for _ in range(90):
        try:
            ssh("192.168.130.10", "sudo docker info --format '{{.Swarm.LocalNodeState}}'",
                timeout=5)
            return
        except Exception:
            time.sleep(2)
    raise RuntimeError("manager did not restart")


def start_stopped():
    start_manager()
    for vm in VMS[1:]:
        if libvirt_state(vm) == "shut off":
            subprocess.run(["virsh", "-c", "qemu:///system", "start", vm], check=True)


def stop_lab():
    for vm in VMS[1:]:
        if libvirt_state(vm) == "running":
            subprocess.run(["virsh", "-c", "qemu:///system", "shutdown", vm], check=True)
    if libvirt_state(VMS[0]) == "running":
        subprocess.run(["virsh", "-c", "qemu:///system", "shutdown", VMS[0]], check=True)
    for _ in range(90):
        if all(libvirt_state(vm) == "shut off" for vm in VMS):
            return
        time.sleep(2)
    raise RuntimeError("lab shutdown timed out")


def prepare(backend, network, log):
    current = subprocess.run(["tofu", "output", "-raw", "backend"], cwd=LAB,
                             capture_output=True, text=True).stdout.strip()
    if current == backend:
        start_stopped()
    elif current:
        # OpenTofu's join-token data source is evaluated even during destroy.
        # Keep the old manager reachable until the backend switch destroys it.
        start_manager()
    command = [str(LAB / "scale.sh"), "--backend", backend]
    if network == "kollaps":
        command.append("--kollaps")
    command.append("3")
    if log.exists():
        number = 2
        while log.with_name(f"{log.stem}-retry-{number:02d}{log.suffix}").exists():
            number += 1
        log = log.with_name(f"{log.stem}-retry-{number:02d}{log.suffix}")
    with log.open("x") as stream:
        subprocess.run(command, cwd=LAB, stdout=stream, stderr=subprocess.STDOUT,
                       check=True, timeout=900)

def campaign(pilot, pilot_id="pilot-01"):
    if not pilot:
        for backend in ("etcd", "couchdb"):
            for network in ("local", "kollaps"):
                for test in TESTS:
                    checks = list((ROOT / "results/pilot" / backend / network / test).glob("pilot-*/validation.json"))
                    if not any(__import__("json").loads(check.read_text())["validated"] for check in checks):
                        raise RuntimeError(f"review/validate pilot for {backend}/{network}/{test} first")
    configurations = [(backend, network) for backend in ("etcd", "couchdb")
                      for network in ("local", "kollaps")]
    parameters = load_config(pilot)
    limits = {
        "test1": 120 + 2 * (
            parameters["test1"]["uploads"] / parameters["test1"]["upload_rate_per_s"] +
            4 * parameters["test1"]["invocations_per_destination"] /
            parameters["test1"]["invocation_rate_per_s"] +
            (parameters["test1"]["uploads"] +
             4 * (parameters["test1"]["invocations_per_destination"] + 1)) *
            parameters["test1"]["request_timeout_s"]),
        "test2": 120 + 2 * parameters["test2"]["cycles"] * (
            parameters["test2"]["deadline_s"] + parameters["test2"]["request_timeout_s"]),
        "test3": 120 + 3 * sum(parameters["test3"][key] for key in
                              ("baseline_s", "partition_s", "recovery_s")),
    }
    for backend, network in configurations:
        folder = ROOT / "results" / ("pilot" if pilot else "definitive") / backend / network
        folder.mkdir(parents=True, exist_ok=True)
        if pilot and all(
            (folder / test / pilot_id / "validation.json").exists()
            and __import__("json").loads((folder / test / pilot_id / "validation.json").read_text())["validated"]
            for test in TESTS
        ):
            print(f"Already completed configuration: {backend}/{network}/{pilot_id}; skipping deployment",
                  flush=True)
            continue
        try:
            prepare(backend, network, folder / (f"deployment-{pilot_id}.log" if pilot else "deployment.log"))
            for test in TESTS:
                for repeat in range(1 if pilot else load_config()["repetitions"]):
                    # One generator/test at a time; stop on invalid or failed run.
                    run_id = pilot_id if pilot else f"run-{repeat+1:02d}"
                    existing = folder / test / run_id
                    if existing.exists():
                        import json
                        valid_file = existing / "validation.json"
                        manifest_file = existing / "manifest.json"
                        if (pilot and valid_file.exists() and manifest_file.exists()
                                and json.loads(valid_file.read_text())["validated"]
                                and json.loads(manifest_file.read_text())["parameters"] == parameters):
                            print(f"Already validated: {backend}/{network}/{test}/{run_id}; leaving raw data untouched",
                                  flush=True)
                            continue
                        raise FileExistsError(f"refusing to overwrite existing run: {existing}")
                    script = {"test1": "test1_performance.py", "test2": "test2_visibility.py",
                              "test3": "test3_partition.py"}[test]
                    command = [sys.executable, str(ROOT / script), "--backend", backend,
                               "--network", network, "--run-id", run_id]
                    if pilot:
                        command.append("--pilot")
                    result = subprocess.run(command, cwd=ROOT, check=False, timeout=limits[test])
                    if result.returncode:
                        raise RuntimeError(f"{backend}/{network}/{test}/{run_id} failed; see results")
        finally:
            # One restart AFTER Test 1, Test 2 and Test 3 for this configuration.
            # Switches of backend destroy/recreate only when the next config starts.
            if network == "kollaps":
                # scale.sh owns the Dashboard; stop agents before stopping VMs.
                with folder.joinpath(f"kollaps-stop-{pilot_id}.log" if pilot else "kollaps-stop.log").open("x") as stream:
                    subprocess.run([str(LAB / "scale.sh"), "--backend", backend, "3"],
                                   cwd=LAB, stdout=stream, stderr=subprocess.STDOUT, check=True)
            stop_lab()
            if pilot:
                from summarize import summarize_pilots
                summarize_pilots()
    print("All pilots completed; definitive campaign NOT started." if pilot
          else "Definitive runs complete; validate and summarize before interpretation.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("pilot-all", "definitive-all"))
    parser.add_argument("--confirm-reviewed-pilots", action="store_true")
    parser.add_argument("--pilot-id", default="pilot-01")
    args = parser.parse_args()
    if args.command == "pilot-all":
        if not args.pilot_id.startswith("pilot-") or "/" in args.pilot_id:
            parser.error("--pilot-id must be pilot-<identifier>")
        campaign(True, args.pilot_id)
    elif args.confirm_reviewed_pilots:
        campaign(False)
    else:
        parser.error("definitive-all requires --confirm-reviewed-pilots")
