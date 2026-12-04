#!/usr/bin/env bash
# Usage: ./scale.sh [--backend couchdb|etcd] [--kollaps] <worker_count>
# Scale-out: apply, then sync ./swarm to the manager and (re)deploy.
# Scale-in:  drain the doomed workers first, apply, remove dead workers from the swarm, redeploy.
# The store tier is fixed per backend; change its size only on a fresh cluster.
# SKIP_DEPLOY=1 ./scale.sh N  -> infrastructure only.
set -euo pipefail
cd "$(dirname "$0")"

BACKEND=couchdb
KOLLAPS=0
N=
while (( $# )); do
  case "$1" in
    --backend) BACKEND="${2:?--backend needs couchdb or etcd}"; shift 2 ;;
    --kollaps) KOLLAPS=1; shift ;;
    -h|--help) echo "usage: ./scale.sh [--backend couchdb|etcd] [--kollaps] <worker_count>"; exit 0 ;;
    *) [[ -z "$N" && "$1" =~ ^[0-9]+$ ]] || { echo "unexpected argument: $1" >&2; exit 2; }; N="$1"; shift ;;
  esac
done
[[ "$BACKEND" == couchdb || "$BACKEND" == etcd ]] || { echo "invalid backend: $BACKEND" >&2; exit 2; }
[[ -n "$N" ]] || { echo "worker count required" >&2; exit 2; }
if (( KOLLAPS )); then
  (( N == 3 )) || { echo "--kollaps requires three workers" >&2; exit 2; }
  [[ "${SKIP_DEPLOY:-0}" != 1 ]] || { echo "--kollaps requires deployment" >&2; exit 2; }
fi
TF=${TF:-tofu}
command -v "$TF" >/dev/null || { echo "OpenTofu (tofu) not found in PATH"; exit 1; }
KEY=${JFN_SSH_KEY:-$HOME/.ssh/jfn_lab}
SSH_OPTS=(-i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)

MGR=$("$TF" output -raw manager_ip 2>/dev/null || true)
CUR=$("$TF" output -json worker_ips 2>/dev/null | jq 'length' 2>/dev/null || echo 0)
MEMBERS=$("$TF" output -json member_ips 2>/dev/null | jq 'length' 2>/dev/null || echo 0)
mgr() { ssh "${SSH_OPTS[@]}" "debian@$MGR" "$@"; }

# Kollaps /stop is asynchronous; do not destroy VMs or claim an un-emulated
# deployment until its bare-metal agents have relinquished the qdiscs.
stop_kollaps() {
  docker container inspect kollaps-regional-dashboard >/dev/null 2>&1 || return 0
  [[ "$(docker inspect -f '{{ index .Config.Labels "com.jfn.kollaps.profile" }}' kollaps-regional-dashboard)" == regional-wan ]] ||
    { echo "unrecognized Kollaps dashboard; leaving it untouched" >&2; return 1; }
  if [[ "$(docker inspect -f '{{.State.Running}}' kollaps-regional-dashboard)" == true ]]; then
    curl -fsS --max-time 15 http://127.0.0.1:8088/stop >/dev/null
    stopped=0
    for _ in $(seq 1 60); do
      active=0
      for ip in 192.168.130.{10,20,21,22,30,31,32}; do
        if ssh "${SSH_OPTS[@]}" "debian@$ip" 'sudo pgrep -x emulationcore >/dev/null' 2>/dev/null; then active=1; fi
      done
      if (( ! active )); then stopped=1; break; fi
      sleep 2
    done
    (( stopped )) || { echo "Kollaps agents are still active; refusing to replace the lab" >&2; return 1; }
  fi
  docker stop kollaps-regional-dashboard >/dev/null
}

# A backend switch cannot reuse the previous database volumes or swarm members.
# Destroy the old lab before changing the backend; the original golden image is never touched.
CURRENT=$("$TF" output -raw backend 2>/dev/null || true)
if [[ -z "$CURRENT" && -n "$MGR" ]]; then CURRENT=couchdb; fi # pre-flag lab
if (( KOLLAPS )) && [[ "$CURRENT" == "$BACKEND" ]] && (( MEMBERS != 0 && MEMBERS != 3 )); then
  echo "--kollaps cannot change an existing $MEMBERS-member store; use a fresh three-member lab" >&2
  exit 2
fi
if [[ "$CURRENT" != "$BACKEND" || "$KOLLAPS" == 0 ]]; then stop_kollaps; fi
if [[ -n "$CURRENT" && "$CURRENT" != "$BACKEND" ]]; then
  echo ">> replacing disposable $CURRENT lab with fresh $BACKEND lab"
  "$TF" destroy -auto-approve -var="backend=$CURRENT"
  MGR=; CUR=0
fi

if [[ -n "$MGR" ]] && (( N < CUR )); then
  echo ">> draining workers $N..$((CUR-1))"
  for ((i=N; i<CUR; i++)); do
    mgr sudo docker node update --availability drain "jfn-worker-$i" || true
  done
  echo ">> waiting ${DRAIN_WAIT:-30}s for the drained nodes to stop"
  sleep "${DRAIN_WAIT:-30}"
fi

echo "worker_count = $N" > worker.auto.tfvars   # persists the choice
apply_vars=(-var="backend=$BACKEND")
if (( KOLLAPS )); then
  apply_vars+=(-var="couchdb_count=3" -var="etcd_count=3")
fi
"$TF" apply -auto-approve "${apply_vars[@]}"
MGR=$("$TF" output -raw manager_ip)

if (( N < CUR )); then
  echo ">> removing dead workers from the swarm"
  sleep 15
  mgr "sudo docker node ls --format '{{.Hostname}} {{.Status}}'" \
    | awk '$1 ~ /^jfn-worker-/ && $2=="Down" {print $1}' \
    | while read -r node; do mgr sudo docker node rm --force "$node"; done
fi

if [[ "${SKIP_DEPLOY:-0}" != 1 ]]; then
  echo ">> syncing ./swarm to the manager and deploying"
  mgr 'rm -rf /tmp/jfn-swarm'
  scp "${SSH_OPTS[@]}" -q -r swarm "debian@$MGR:/tmp/jfn-swarm"
  mgr "sudo mkdir -p /opt/jfn && sudo cp -r /tmp/jfn-swarm/. /opt/jfn/ && sudo chmod +x /opt/jfn/*.sh && sudo /opt/jfn/deploy.sh"
fi
if (( KOLLAPS )); then
  echo ">> activating and verifying Kollaps regional WAN"
  "./kollaps/deploy_regional_wan.sh"
  "./kollaps/verify_regional_wan.sh" \
    "/tmp/opencode/jfn-${BACKEND}-regional-verification.csv"
fi
mgr sudo docker node ls
