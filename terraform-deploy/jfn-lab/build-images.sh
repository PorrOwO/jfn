#!/usr/bin/env bash
# Build both source snapshots carried by this checkout/tag. Other Git
# branches are not required when someone checks out the thesis tag alone.
# Output is a Docker archive suitable for loading into the new golden VM.
set -euo pipefail
ROOT="$(git rev-parse --show-toplevel)"
OUT="${1:-/tmp/opencode/jfn-deployment-images.tar}"

build() {
  local variant="$1" tag="$2" dir="$ROOT/sources/$1" revision name
  revision=$(awk -v key="$variant" '$1 == key {print $2}' "$ROOT/sources/SOURCE_COMMITS")
  [[ "$revision" =~ ^[0-9a-f]{40}$ && -f "$dir/docker/Dockerfile.runner" ]] ||
    { echo "missing source snapshot or revision for $variant" >&2; exit 1; }
  for name in function_catalog provisioner gateway runner singleton; do
    docker build --pull=false -f "$dir/docker/Dockerfile.$name" \
      --label "org.opencontainers.image.revision=$revision" \
      -t "jfn/$name:$tag" "$dir"
  done
}

build couchdb eventual
build etcd strong

images=(docker:25-cli nginx:alpine jolielang/jocker
  couchdb@sha256:0ba6b4b8dd823232185fa2c7de04634b925be62f97c9b7cbece7dd9119470e17
  quay.io/coreos/etcd:v3.5.9)
for tag in eventual strong; do
  for name in function_catalog provisioner gateway runner singleton; do
    images+=("jfn/$name:$tag")
  done
done
for image in "${images[@]}"; do docker image inspect "$image" >/dev/null; done
docker save -o "$OUT" "${images[@]}"
echo "Built both backends and saved ${#images[@]} images to $OUT"
