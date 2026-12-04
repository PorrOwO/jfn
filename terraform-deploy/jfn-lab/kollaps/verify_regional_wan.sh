#!/usr/bin/env bash
# Verify Kollaps agents and expected RTTs for the active regional WAN profile.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
KEY="${JFN_SSH_KEY:-$HOME/.ssh/jfn_lab}"
OUT="${1:-$ROOT/verification.csv}"
SSH_OPTS=(-i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=no
          -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)

for host in 192.168.130.10 192.168.130.20 192.168.130.21 192.168.130.22 \
            192.168.130.30 192.168.130.31 192.168.130.32; do
  ssh "${SSH_OPTS[@]}" "debian@$host" \
    'sudo ss -ltn | grep -q ":7073" && sudo tc qdisc show dev ens3 | grep -q "qdisc prio"'
done

printf 'path,source_ip,destination_ip,expected_rtt_ms,measured_rtt_ms,passes\n' > "$OUT"
failed=0
while IFS=' ' read -r label src dst expected tolerance; do
  ping_output="$(ssh -n "${SSH_OPTS[@]}" "debian@$src" \
    "ping -n -q -c 5 -i 0.2 -W 2 $dst" 2>&1)"
  measured="$(awk -F/ '/rtt min/ {print $5}' <<<"$ping_output")"
  if [[ -z "$measured" ]]; then
    echo "no ping summary for $label: $ping_output" >&2
    failed=1
    continue
  fi
  if awk -v got="$measured" -v want="$expected" -v tol="$tolerance" \
       'BEGIN {exit !(got >= want-tol && got <= want+tol)}'; then
    passes=true
  else
    passes=false
    failed=1
  fi
  printf '%s,%s,%s,%s,%s,%s\n' "$label" "$src" "$dst" "$expected" "$measured" "$passes" >> "$OUT"
  printf '%-28s expected=%5sms measured=%7sms %s\n' "$label" "$expected" "$measured" "$passes"
done <<'EOF'
same-region-europe 192.168.130.20 192.168.130.30 4 12
same-region-north-america 192.168.130.21 192.168.130.31 4 12
same-region-asia-pacific 192.168.130.22 192.168.130.32 4 12
europe-to-north-america 192.168.130.20 192.168.130.31 74 25
europe-to-asia-pacific 192.168.130.20 192.168.130.32 244 40
north-america-to-asia-pacific 192.168.130.21 192.168.130.32 164 35
EOF

(( failed == 0 )) || { echo "regional RTT verification failed; see $OUT" >&2; exit 1; }
echo "Kollaps regional RTT verification passed; CSV: $OUT"
