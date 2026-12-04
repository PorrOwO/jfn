#!/usr/bin/env bash
# Runs ON THE MANAGER as root (scale.sh calls it). Idempotent.
#  1. waits for the expected workers and store member VMs to be Ready in the swarm
#  2. labels them (jfn-role=worker|member)
#  3. regenerates nginx.conf from the live worker list
#  4. deploys the chosen store stack and waits until every member is healthy
#  5. deploys the JFN stack (one JFN node per worker + nginx)
set -euo pipefail
cd "$(dirname "$0")"
source generated/cluster.env
export STORE_ENDPOINTS BACKEND COUCHDB_USER COUCHDB_PASSWORD

# "<hostname> <ip>" of READY swarm nodes whose hostname starts with $1
ready_nodes() {
  docker node ls --format '{{.ID}} {{.Hostname}}' \
    | awk -v p="$1" 'index($2,p)==1 {print $1}' \
    | xargs -r docker node inspect --format '{{.Description.Hostname}} {{.Status.Addr}} {{.Status.State}}' \
    | awk '$3=="ready" {print $1, $2}' | sort -V
}

echo ">> waiting for $WORKER_COUNT workers and $MEMBER_COUNT $BACKEND VMs"
for _ in $(seq 1 120); do
  w=$(ready_nodes jfn-worker- | wc -l); c=$(ready_nodes jfn-member- | wc -l)
  (( w >= WORKER_COUNT && c >= MEMBER_COUNT )) && break
  sleep 3
done
if (( w < WORKER_COUNT || c < MEMBER_COUNT )); then
  echo "!! timeout: $w/$WORKER_COUNT workers, $c/$MEMBER_COUNT member VMs ready"; docker node ls; exit 1
fi

ready_nodes jfn-worker-  | while read -r h _; do docker node update --label-add jfn-role=worker  "$h" >/dev/null; done
ready_nodes jfn-member- | while read -r h _; do docker node update --label-add jfn-role=member "$h" >/dev/null; done

SERVERS=$(ready_nodes jfn-worker- | awk '{print "        server " $2 ":8000 max_fails=2 fail_timeout=5s;"}')
[[ -n "$SERVERS" ]] || SERVERS="    server 127.0.0.1:1 down;"
tpl=$(<nginx.conf.tpl)
printf '%s\n' "${tpl/@@SERVERS@@/$SERVERS}" > nginx.conf   # replaces the FIRST marker only; '>' keeps the inode
# validate the generated config before anything uses it
if ! docker run --rm -v "$PWD/nginx.conf:/etc/nginx/nginx.conf:ro" nginx:alpine nginx -t >/tmp/nginx-test.log 2>&1; then
  echo "!! generated nginx.conf is invalid:"; cat /tmp/nginx-test.log; exit 1
fi

# helper for cluster setup API calls: logs status code and body, tolerates benign errors on rerun
cluster_post() {
  local url="$1"
  local payload="$2"
  local step="$3"
  local resp http_code body
  resp=$(curl -s --max-time 10 --connect-timeout 5 -w "\n%{http_code}" -X POST -H "Content-Type: application/json" -d "$payload" "$url" 2>&1)
  http_code=$(echo "$resp" | tail -n1)
  body=$(echo "$resp" | sed '$d')

  echo ">> [cluster_setup] $step -> HTTP $http_code"
  if [[ "$http_code" =~ ^20[01]$ ]]; then
    return 0
  fi
  # 400 with 'already enabled' (with space/underscore) is benign on repeated deploys
  if [[ "$http_code" == "400" ]] && echo "$body" | grep -qiE 'already.*enabled|already.*added|cluster_enabled'; then
    echo ">> [cluster_setup] Notice: $body (harmless, continuing)"
    return 0
  fi
  # 409 conflict when adding an existing node is benign on rerun
  if [[ "$http_code" == "409" ]] && echo "$body" | grep -qiE 'conflict'; then
    echo ">> [cluster_setup] Notice: $body (harmless conflict on rerun, continuing)"
    return 0
  fi
  echo "!! [cluster_setup] ERROR during $step: HTTP $http_code - $body"
  return 1
}

# extract string field from JSON without requiring jq on the manager
get_json_state() {
  sed -n 's/.*"state"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' <<<"$1"
}

# helper to check if target node IP is in cluster_nodes list of CouchDB _membership response
check_cluster_node() {
  local json="$1"
  local target_ip="$2"
  python3 -c "import sys, json
try:
    d = json.loads(sys.argv[1])
    nodes = d.get('cluster_nodes', [])
    sys.exit(0 if any(sys.argv[2] in n for n in nodes) else 1)
except Exception:
    sys.exit(1)
" "$json" "$target_ip"
}

echo ">> deploying $BACKEND"
docker stack deploy --prune --resolve-image never -c generated/store-stack.yaml jfn-store
if [[ "$BACKEND" == couchdb ]]; then
COUCHDB_ENDPOINTS=$STORE_ENDPOINTS
COUCHDB_COUNT=$MEMBER_COUNT
ok=0
for _ in $(seq 1 60); do
  ok=1
  for ep in $COUCHDB_ENDPOINTS; do
    curl -fsS --max-time 3 --connect-timeout 2 "http://$COUCHDB_USER:$COUCHDB_PASSWORD@$ep/_up" 2>/dev/null | grep -q '"status":"ok"' || ok=0
  done
  (( ok )) && break
  sleep 3
done
if (( ! ok )); then echo "!! CouchDB is not healthy"; docker stack ps jfn-store --no-trunc; exit 1; fi
echo ">> CouchDB instances healthy on: $COUCHDB_ENDPOINTS"

# Ensure cluster parameters (q=1, n=COUCHDB_COUNT) via HTTP config API
echo ">> ensuring cluster parameters (q=1, n=$COUCHDB_COUNT) on all CouchDB nodes"
for ep in $COUCHDB_ENDPOINTS; do
  curl -fsS --max-time 5 --connect-timeout 3 -X PUT "http://$COUCHDB_USER:$COUCHDB_PASSWORD@$ep/_node/_local/_config/cluster/q" -d '"1"' >/dev/null || true
  curl -fsS --max-time 5 --connect-timeout 3 -X PUT "http://$COUCHDB_USER:$COUCHDB_PASSWORD@$ep/_node/_local/_config/cluster/n" -d "\"$COUCHDB_COUNT\"" >/dev/null || true
done

# Set up CouchDB cluster
COUCHDB_LIST=($COUCHDB_ENDPOINTS)
COORD_EP="${COUCHDB_LIST[0]}"
COORD_PORT="${COORD_EP##*:}"
COORD_URL="http://$COUCHDB_USER:$COUCHDB_PASSWORD@$COORD_EP"

SETUP_RESP=$(curl -fsS --max-time 5 --connect-timeout 3 "$COORD_URL/_cluster_setup" 2>/dev/null || true)
CLUSTER_STATE=$(get_json_state "$SETUP_RESP")

if (( COUCHDB_COUNT == 1 )); then
  if [[ "$CLUSTER_STATE" != "single_node_enabled" && "$CLUSTER_STATE" != "cluster_finished" ]]; then
    echo ">> configuring single-node CouchDB on $COORD_EP (current state: $CLUSTER_STATE)"
    cluster_post "$COORD_URL/_cluster_setup" \
      "{\"action\": \"enable_single_node\", \"bind_address\": \"0.0.0.0\", \"username\": \"$COUCHDB_USER\", \"password\": \"$COUCHDB_PASSWORD\", \"port\": $COORD_PORT, \"singlenode\": true}" \
      "enable_single_node on $COORD_EP"
  else
    echo ">> single-node CouchDB already configured on $COORD_EP (state: $CLUSTER_STATE)"
  fi
else
  if [[ "$CLUSTER_STATE" != "cluster_finished" ]]; then
    echo ">> configuring CouchDB cluster on coordinator $COORD_EP (current state: $CLUSTER_STATE)"
    if [[ "$CLUSTER_STATE" == "cluster_disabled" ]]; then
      cluster_post "$COORD_URL/_cluster_setup" \
        "{\"action\": \"enable_cluster\", \"bind_address\": \"0.0.0.0\", \"username\": \"$COUCHDB_USER\", \"password\": \"$COUCHDB_PASSWORD\", \"port\": $COORD_PORT, \"node_count\": $COUCHDB_COUNT}" \
        "enable_cluster on coordinator $COORD_EP"
    fi

    for ((i=1; i<${#COUCHDB_LIST[@]}; i++)); do
      NODE_EP="${COUCHDB_LIST[i]}"
      NODE_IP="${NODE_EP%:*}"
      NODE_PORT="${NODE_EP##*:}"
      echo ">> adding node $NODE_IP to CouchDB cluster"
      cluster_post "$COORD_URL/_cluster_setup" \
        "{\"action\": \"enable_cluster\", \"bind_address\": \"0.0.0.0\", \"username\": \"$COUCHDB_USER\", \"password\": \"$COUCHDB_PASSWORD\", \"port\": $NODE_PORT, \"node_count\": $COUCHDB_COUNT, \"remote_node\": \"$NODE_IP\", \"remote_current_user\": \"$COUCHDB_USER\", \"remote_current_password\": \"$COUCHDB_PASSWORD\"}" \
        "enable_cluster on remote $NODE_IP"
      cluster_post "$COORD_URL/_cluster_setup" \
        "{\"action\": \"add_node\", \"host\": \"$NODE_IP\", \"port\": $NODE_PORT, \"username\": \"$COUCHDB_USER\", \"password\": \"$COUCHDB_PASSWORD\"}" \
        "add_node $NODE_IP"
    done

    echo ">> finishing CouchDB cluster setup"
    cluster_post "$COORD_URL/_cluster_setup" \
      '{"action": "finish_cluster"}' \
      "finish_cluster on $COORD_EP"
  else
    echo ">> CouchDB cluster already configured (state: cluster_finished)"
  fi
fi

# Wait until every CouchDB node reports all cluster members in cluster_nodes and system database _users exists
echo ">> waiting for cluster convergence and system databases on all CouchDB nodes..."
ready=0
for _ in $(seq 1 60); do
  ready=1
  for ep in $COUCHDB_ENDPOINTS; do
    node_url="http://$COUCHDB_USER:$COUCHDB_PASSWORD@$ep"
    # verify membership has all nodes in cluster_nodes
    m_json=$(curl -fsS --max-time 5 --connect-timeout 3 "$node_url/_membership" 2>/dev/null || echo "")
    if (( COUCHDB_COUNT > 1 )); then
      for chk_ep in $COUCHDB_ENDPOINTS; do
        chk_ip="${chk_ep%:*}"
        if ! check_cluster_node "$m_json" "$chk_ip"; then
          ready=0
          break
        fi
      done
    fi
    # verify _users exists in _all_dbs
    dbs=$(curl -fsS --max-time 5 --connect-timeout 3 "$node_url/_all_dbs" 2>/dev/null || echo "")
    if ! grep -q '"_users"' <<<"$dbs"; then
      ready=0
    fi
  done
  (( ready )) && break
  sleep 2
done

if (( ! ready )); then
  echo "!! CouchDB cluster did not reach readiness within timeout. Node status:"
  for ep in $COUCHDB_ENDPOINTS; do
    echo "--- Node $ep membership ---"
    curl -s "http://$COUCHDB_USER:$COUCHDB_PASSWORD@$ep/_membership" || true
    echo ""
    echo "--- Node $ep databases ---"
    curl -s "http://$COUCHDB_USER:$COUCHDB_PASSWORD@$ep/_all_dbs" || true
    echo ""
  done
  exit 1
fi
echo ">> CouchDB cluster fully converged and verified on: $COUCHDB_ENDPOINTS"
curl -s "$COORD_URL/_membership"
echo ""
else
  ok=0
  for _ in $(seq 1 60); do
    ok=1
    for ep in $STORE_ENDPOINTS; do
      curl -fsS --max-time 3 "http://$ep/health" 2>/dev/null | grep -q '"health":"true"' || ok=0
    done
    (( ok )) && break
    sleep 3
  done
  if (( ! ok )); then echo "!! etcd is not healthy"; docker stack ps jfn-store --no-trunc; exit 1; fi
  echo ">> etcd healthy on: $STORE_ENDPOINTS"
fi

echo ">> deploying JFN"
export NODE_COMPOSE_HASH=$(sha256sum generated/docker-compose.node.yml | cut -c1-12)
docker stack deploy --prune --resolve-image never -c swarm-stack.yaml jfn

echo ">> waiting for all JFN gateways and catalogs"
ready=0
for _ in $(seq 1 90); do
  ready=1
  replicas=$(docker service ls --filter name=jfn_node-bootstrapper --format '{{.Replicas}}' | head -n1)
  [[ "$replicas" == "$WORKER_COUNT/$WORKER_COUNT" ]] || ready=0
  nginx_replicas=$(docker service ls --filter name=jfn_nginx --format '{{.Replicas}}' | head -n1)
  [[ "$nginx_replicas" == "1/1" ]] || ready=0
  for ip in $(ready_nodes jfn-worker- | awk '{print $2}'); do
    for port in 8000 8002; do
      timeout 3 bash -c "exec 3<>/dev/tcp/$ip/$port" 2>/dev/null || ready=0
    done
  done
  (( ready )) && break
  sleep 2
done
if (( ! ready )); then echo "!! JFN workers did not become ready"; docker service ps jfn_node-bootstrapper --no-trunc; exit 1; fi

cid=$(docker ps -q --filter name=jfn_nginx | head -n1 || true)
if [[ -n "$cid" ]]; then docker kill -s HUP "$cid" >/dev/null && echo ">> nginx reloaded"; fi
docker stack services jfn; docker stack services jfn-store
