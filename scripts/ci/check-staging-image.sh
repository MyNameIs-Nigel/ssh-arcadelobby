#!/bin/sh
# Check a `--target staging` image: ARM64, nothing from the durability stack
# inside it, the entrypoint refuses a replica URL it cannot honour, and it
# still boots and advertises its version exactly like the production image
# (this repo's smoke-image.sh). Keep identical in every fleet repo.
set -eu
image=${1:?Usage: check-staging-image.sh IMAGE VERSION}
version=${2:?Usage: check-staging-image.sh IMAGE VERSION}
platform=linux/arm64

arch=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image")
if [ "$arch" != "$platform" ]; then
  echo "Staging image is $arch, want $platform." >&2
  exit 1
fi

docker run --rm --platform "$platform" --network none --entrypoint sh "$image" -c '
  for f in /usr/local/bin/litestream /etc/litestream.yml /app/restore-check; do
    if [ -e "$f" ]; then echo "Staging image must not contain $f" >&2; exit 1; fi
  done
  if command -v litestream >/dev/null 2>&1; then echo "litestream is on PATH" >&2; exit 1; fi
'

# A staging image handed a replica URL must refuse to start, not try to use it.
if out=$(docker run --rm --platform "$platform" --network none --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges \
  -e LITESTREAM_REPLICA_URL=s3://staging-guard.invalid/db "$image" 2>&1); then
  echo "Staging image started with a replica URL configured:" >&2
  echo "$out" >&2
  exit 1
fi
case "$out" in
  *"has no litestream"*) ;;
  *) echo "Unexpected failure with a replica URL configured:" >&2; echo "$out" >&2; exit 1 ;;
esac

IMAGE_PLATFORM=$platform "$(dirname "$0")/smoke-image.sh" "$image" "$version"
echo "Staging image $image OK."
