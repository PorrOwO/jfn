#!/usr/bin/env bash
# Deploy the regional Kollaps bare-metal profile to the active JFN lab.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
KOLLAPS_SRC="${KOLLAPS_SRC:-/tmp/opencode/Kollaps}"
KEY="${JFN_SSH_KEY:-$HOME/.ssh/jfn_lab}"
REMOTE_DIR=/opt/kollaps/baremetal-regional
DASHBOARD=kollaps-regional-dashboard
IMAGE=dashboard:2.0
HOSTS=(
  "manager:192.168.130.10"
  "worker0:192.168.130.20"
  "worker1:192.168.130.21"
  "worker2:192.168.130.22"
  "store0:192.168.130.30"
  "store1:192.168.130.31"
  "store2:192.168.130.32"
)
SSH_OPTS=(-i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=no
          -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)

[[ -x "$KOLLAPS_SRC/baremetal/emulationcore" ]] || {
  echo "Kollaps checkout missing at $KOLLAPS_SRC" >&2; exit 1;
}
[[ -r "$KEY" ]] || { echo "SSH key not readable: $KEY" >&2; exit 1; }

# Safe re-run / backend-switch support: stop only the Dashboard container that
# this script owns, which also asks the remote controller to clean up its qdiscs.
if docker container inspect "$DASHBOARD" >/dev/null 2>&1; then
  profile="$(docker inspect -f '{{ index .Config.Labels "com.jfn.kollaps.profile" }}' "$DASHBOARD")"
  if [[ "$profile" != "regional-wan" ]]; then
    echo "Container $DASHBOARD exists but is not marked as this JFN Kollaps profile." >&2
    exit 1
  fi
  curl -fsS --max-time 15 http://127.0.0.1:8088/stop >/dev/null 2>&1 || true
  # /stop is asynchronous in Kollaps. Wait for all bare-metal cores to exit
  # before replacing their files or changing the active topology.
  stopped=0
  for _ in $(seq 1 60); do
    active=0
    for entry in "${HOSTS[@]}"; do
      host="${entry#*:}"
      if ssh "${SSH_OPTS[@]}" "debian@$host" 'sudo pgrep -x emulationcore >/dev/null' 2>/dev/null; then
        active=1
      fi
    done
    if (( ! active )); then stopped=1; break; fi
    sleep 2
  done
  if (( ! stopped )); then
    echo "Kollaps cores did not stop; leaving the existing profile intact." >&2
    exit 1
  fi
  docker stop "$DASHBOARD" >/dev/null
  docker rm "$DASHBOARD" >/dev/null
fi

STAGE="$(mktemp -d /tmp/opencode/kollaps-regional.XXXXXX)"
cleanup() {
  rm -rf "$STAGE"
}
trap cleanup EXIT
cp -a "$KOLLAPS_SRC/baremetal/." "$STAGE/"
cp "$ROOT/regional-wan.xml" "$STAGE/topology.xml"
mkdir -p "$STAGE/.ssh"
cp "$ROOT/ssh_config" "$STAGE/.ssh/config"
chmod 600 "$STAGE/.ssh/config"

# The upstream start.sh assumes eth0; these VMs use ens3. Detect the default
# route interface at runtime instead of hard-coding an interface name.
python3 - "$STAGE/start.sh" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
text = path.read_text()
old = 'networkdevice="eth0"'
new = '''networkdevice="${KOLLAPS_NETWORK_DEVICE:-$(ip -o route show default | awk 'NR==1 {print $5}')}"
if [ -z "$networkdevice" ]; then
  echo "Could not determine Kollaps network interface" >&2
  exit 1
fi'''
if old not in text:
    raise SystemExit(f"expected upstream interface assignment missing in {path}")
path.write_text(text.replace(old, new))
PY
chmod 755 "$STAGE/start.sh" "$STAGE/controller" "$STAGE/emulationcore" "$STAGE/communicationmanager"

for entry in "${HOSTS[@]}"; do
  alias="${entry%%:*}"
  host="${entry#*:}"
  echo ">> install Kollaps on $alias ($host)"
  ssh "${SSH_OPTS[@]}" "debian@$host" \
    'set -eu; sudo -n tc -V >/dev/null; sudo -n modprobe sch_netem; test "$(uname -r | cut -d. -f1)" -ge 5; ip -o route show default | grep -q "dev ens3"'
  ssh "${SSH_OPTS[@]}" "debian@$host" "sudo mkdir -p '$REMOTE_DIR'"
  tar -C "$STAGE" -cf - . | ssh "${SSH_OPTS[@]}" "debian@$host" \
    "sudo tar -xf - -C '$REMOTE_DIR' && sudo chown -R debian:debian '$REMOTE_DIR' && sudo chmod 755 '$REMOTE_DIR/start.sh' '$REMOTE_DIR/controller' '$REMOTE_DIR/emulationcore' '$REMOTE_DIR/communicationmanager'"
done

# Stage topology + non-secret SSH aliases in the official dashboard build
# context. Mount the private key read-only only when running the dashboard.
mkdir -p "$KOLLAPS_SRC/baremetal/.ssh"
cp "$ROOT/ssh_config" "$KOLLAPS_SRC/baremetal/.ssh/config"
chmod 600 "$KOLLAPS_SRC/baremetal/.ssh/config"
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  cp "$ROOT/regional-wan.xml" "$KOLLAPS_SRC/baremetal/topology.xml"
  (cd "$KOLLAPS_SRC" && docker build --pull=false -f dockerfiles/Dashboard -t "$IMAGE" .)
fi

if ss -ltnH | awk '$4 ~ /:8088$/ {found=1} END {exit !found}'; then
  echo "Host port 8088 is already in use." >&2; exit 1
fi
docker run -d --name "$DASHBOARD" --label com.jfn.kollaps.profile=regional-wan \
  --network host --restart unless-stopped --security-opt label=disable \
  -v "$KEY:/run/secrets/jfn_lab:ro" \
  -v "$ROOT/regional-wan.xml:/Kollaps/baremetal/topology.xml:ro" \
  --entrypoint /bin/sh "$IMAGE" \
  -c 'install -m 600 /run/secrets/jfn_lab /root/.ssh/jfn_lab && exec python3 -u kollaps/Dashboard.py baremetal/topology.xml'

echo ">> wait for Dashboard SSH readiness"
ready=0
for _ in $(seq 1 120); do
  logs="$(docker logs "$DASHBOARD" 2>&1 || true)"
  if curl -fsS --max-time 2 http://127.0.0.1:8088/ >/dev/null 2>&1 \
      && grep -q 'Controller and host machines: up!' <<<"$logs"; then
    ready=1; break
  fi
  sleep 2
done
if (( ! ready )); then docker logs --tail 100 "$DASHBOARD" >&2; exit 1; fi

echo ">> initialize bare-metal nodes"
curl -fsS --max-time 10 http://127.0.0.1:8088/initialize >/dev/null
initialized=0
for _ in $(seq 1 90); do
  page="$(curl -fsS --max-time 3 http://127.0.0.1:8088/ 2>/dev/null || true)"
  if [[ "$(grep -o 'Initialized' <<<"$page" | wc -l)" -ge 7 ]]; then
    initialized=1; break
  fi
  sleep 2
done
if (( ! initialized )); then docker logs --tail 150 "$DASHBOARD" >&2; exit 1; fi

echo ">> start regional WAN profile"
started=0
for _ in $(seq 1 90); do
  # The baremetal Dashboard returns before its background initialization and
  # start commands finish. Keep requesting START until it accepts the command.
  logs="$(docker logs "$DASHBOARD" 2>&1 || true)"
  if grep -qiE "controller.*topology.xml start|controller.*regional-wan.xml start" <<<"$logs"; then
    started=1; break
  fi
  curl -fsS --max-time 10 http://127.0.0.1:8088/start >/dev/null || true
  sleep 2
done
if (( ! started )); then docker logs --tail 150 "$DASHBOARD" >&2; exit 1; fi
sleep 5

echo ">> verifying baremetal listeners and traffic-control qdiscs"
for entry in "${HOSTS[@]}"; do
  host="${entry#*:}"
  ssh "${SSH_OPTS[@]}" "debian@$host" \
    'set -eu; sudo ss -ltn | grep -q ":7073"; sudo tc qdisc show dev ens3 | grep -q "qdisc prio"'
done
echo "Kollaps regional WAN active at http://127.0.0.1:8088/"
docker logs --tail 40 "$DASHBOARD"
