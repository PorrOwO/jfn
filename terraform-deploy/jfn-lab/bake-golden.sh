#!/usr/bin/env bash
# Boot a disposable copy of the ORIGINAL golden image, load images, then freeze it.
# Uses libvirt's system pool; never writes to the original.
set -euo pipefail
cd "$(dirname "$0")"
SOURCE=/var/lib/libvirt/images/jfn-golden-final-v1.qcow2
DEST=/var/lib/libvirt/images/jfn-golden-deployment-v2.qcow2
ARCHIVE="${1:-/tmp/opencode/jfn-deployment-images.tar}"
KEY="${JFN_SSH_KEY:-$HOME/.ssh/jfn_lab}"
NAME=jfn-golden-builder
[[ -r "$ARCHIVE" && -r "$KEY" && -r "$KEY.pub" ]] || { echo "missing image archive or SSH key" >&2; exit 1; }
if virsh -c qemu:///system vol-info "$(basename "$DEST")" default >/dev/null 2>&1; then
  echo "$DEST already exists; refusing to overwrite" >&2; exit 1
fi
virsh -c qemu:///system vol-info "$(basename "$SOURCE")" default >/dev/null
virsh -c qemu:///system net-info default | grep '^Active: *yes' >/dev/null
if virsh -c qemu:///system dominfo "$NAME" >/dev/null 2>&1; then
  echo "VM $NAME already exists; refusing to overwrite it" >&2; exit 1
fi

stage="$(mktemp -d /tmp/opencode/jfn-golden.XXXXXX)"
trap 'rm -rf "$stage"' EXIT
cat > "$stage/user-data" <<EOF
#cloud-config
hostname: $NAME
ssh_authorized_keys:
  - $(cat "$KEY.pub")
EOF
# The original is intentionally mode 0444. vol-clone inherits that mode,
# making the result unbootable. Create a writable qcow2 overlay instead.
cat > "$stage/golden-volume.xml" <<EOF
<volume>
  <name>$(basename "$DEST")</name>
  <capacity unit='GiB'>20</capacity>
  <target>
    <format type='qcow2'/>
    <permissions>
      <mode>0644</mode>
      <owner>$(id -u qemu)</owner>
      <group>$(id -g qemu)</group>
    </permissions>
  </target>
  <backingStore>
    <path>$SOURCE</path>
    <format type='qcow2'/>
  </backingStore>
</volume>
EOF
virsh -c qemu:///system vol-create default "$stage/golden-volume.xml"
virt-install --connect qemu:///system --name "$NAME" --memory 2048 --vcpus 2 \
  --import --os-variant debian12 --disk "vol=default/$(basename "$DEST"),format=qcow2" \
  --network network=default --cloud-init "user-data=$stage/user-data" \
  --noautoconsole

ip=
for _ in $(seq 1 120); do
  ip="$(virsh -c qemu:///system domifaddr "$NAME" --source lease 2>/dev/null |
    awk '/ipv4/ {split($4,a,"/"); print a[1]; exit}')"
  [[ -n "$ip" ]] && break
  sleep 3
done
[[ -n "$ip" ]] || { echo "could not find builder DHCP address; VM/disk retained for inspection" >&2; exit 1; }
ssh_opts=(-i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)
for _ in $(seq 1 90); do
  ssh "${ssh_opts[@]}" "debian@$ip" 'cloud-init status --wait' && break
  sleep 3
done
scp "${ssh_opts[@]}" "$ARCHIVE" "debian@$ip:/tmp/jfn-deployment-images.tar"
ssh "${ssh_opts[@]}" "debian@$ip" \
  'sudo docker load -i /tmp/jfn-deployment-images.tar &&
   for backend in eventual strong; do
     for service in function_catalog provisioner gateway runner singleton; do
       sudo docker image inspect "jfn/$service:$backend" >/dev/null || exit 1
     done
   done &&
   sudo docker image inspect docker:25-cli nginx:alpine jolielang/jocker quay.io/coreos/etcd:v3.5.9 >/dev/null &&
   sudo docker image inspect "couchdb@sha256:0ba6b4b8dd823232185fa2c7de04634b925be62f97c9b7cbece7dd9119470e17" >/dev/null &&
   rm /tmp/jfn-deployment-images.tar && sudo cloud-init clean --logs && sudo shutdown -h now'
for _ in $(seq 1 90); do
  [[ "$(virsh -c qemu:///system domstate "$NAME")" == "shut off" ]] && break
  sleep 3
done
[[ "$(virsh -c qemu:///system domstate "$NAME")" == "shut off" ]] ||
  { echo "builder did not shut down; leaving VM for inspection" >&2; exit 1; }
virsh -c qemu:///system undefine "$NAME" --nvram 2>/dev/null ||
  virsh -c qemu:///system undefine "$NAME"
echo "Frozen golden image: $DEST (original unchanged)"
