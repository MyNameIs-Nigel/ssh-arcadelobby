#!/bin/sh
# Runs on the STAGING EC2 host via SSM, from .github/workflows/staging.yml.
# Keep this script and test_deploy_staging.py identical in every fleet repo
# (ssh-arcadelobby, ssh-farm, ssh-moonminer, ssh-chess, ssh-bulletin).
#
# Deliberately simpler than remote-deploy.sh: no rollback. Staging holds no
# data worth protecting and a broken build is fixed by the next merge, so a
# failed deploy just fails loudly (the workflow goes red) and leaves the new
# container in place to be inspected.
set -eu
: "${SERVICE:?}" "${IMAGE:?}" "${VERSION:?}"
case "$SERVICE" in
  router) REPO=ssh-arcadelobby; IMAGE_KEY=ROUTER_IMAGE ;;
  farm) REPO=ssh-farm; IMAGE_KEY=FARM_IMAGE ;;
  moonminer) REPO=ssh-moonminer; IMAGE_KEY=MOONMINER_IMAGE ;;
  chess) REPO=ssh-chess; IMAGE_KEY=CHESS_IMAGE ;;
  bulletin) REPO=ssh-bulletin; IMAGE_KEY=BULLETIN_IMAGE ;;
  *) echo 'Unknown service' >&2; exit 1 ;;
esac
IMAGE_REPO="ghcr.io/mynameis-nigel/$REPO"
if ! printf '%s\n' "$IMAGE" | grep -Eq "^${IMAGE_REPO}@sha256:[0-9a-f]{64}$"; then
  echo "IMAGE must be $IMAGE_REPO@sha256:<digest>" >&2; exit 1
fi
if ! printf '%s\n' "$VERSION" | grep -Eq '^staging\.[0-9a-f]{7,40}$'; then
  echo 'VERSION must be staging.<commit>' >&2; exit 1
fi
cd "${COMPOSE_DIR:-/srv/ssharcade}"
# Written only by staging-host-setup.sh. Belt and braces on top of the
# workflow's separate STAGING_* variables: this script must never be able to
# reconfigure a production host.
if [ ! -f .ssharcade-staging ]; then
  echo 'Refusing: this host is not marked as staging (.ssharcade-staging missing).' >&2
  exit 1
fi
# Compose prefers a shell variable over .env: an inherited image key would
# silently override the pin written below.
unset "$IMAGE_KEY"
# GitHub concurrency is per repository; the host lock covers the whole fleet.
exec 9>.deploy.lock
flock -w 600 9

set_image() {
  target=$(mktemp .env.XXXXXX)
  # Drop every spelling of the key Compose accepts, keep everything else
  # (BULLETIN_OWNER_FINGERPRINT, other services' pins) without printing it.
  if [ -f .env ]; then
    awk -v key="$IMAGE_KEY" '$0 !~ ("^[[:space:]]*(export[[:space:]]+)?" key "([[:space:]]*[=:]|[[:space:]]*$)")' .env > "$target"
  fi
  printf '%s=%s\n' "$IMAGE_KEY" "$1" >> "$target"
  chmod 600 "$target"
  mv "$target" .env
}
banner() {
  docker compose exec -T "$SERVICE" sh -c 'timeout 5 nc 127.0.0.1 2222 </dev/null | head -1' 2>/dev/null | tr -d '\r\n'
}

docker pull --quiet --platform linux/arm64 "$IMAGE"
if [ "$SERVICE" = router ]; then
  # The router release carries the fleet config. `>` truncates in place, so
  # the single-file games.toml bind mount keeps its inode.
  : "${COMPOSE_B64:?}" "${GAMES_B64:?}"
  printf '%s' "$COMPOSE_B64" | base64 -d > docker-compose.yml
  printf '%s' "$GAMES_B64" | base64 -d > games.toml
fi
set_image "$IMAGE"
if ! docker compose config --images | grep -Fxq "$IMAGE"; then
  echo 'Compose does not resolve to the requested image.' >&2
  exit 1
fi
if [ "$SERVICE" = router ]; then
  # Converge the whole fleet on the new config: Compose recreates only the
  # services whose rendered config changed, and pulls `:staging` for any
  # service that has never been pinned.
  docker compose up -d --pull missing --remove-orphans
else
  docker compose up -d --no-deps --pull never "$SERVICE"
fi

attempt=0
got=''
while [ "$attempt" -lt "${PROBE_ATTEMPTS:-30}" ]; do
  got=$(banner || true)
  if [ "$got" = "SSH-2.0-$VERSION" ]; then
    # No rollback means no reason to keep the previous image: reclaim the disk.
    docker image prune -af >/dev/null || true
    echo "Deployed $SERVICE $VERSION ($IMAGE)"
    exit 0
  fi
  sleep 2
  attempt=$((attempt + 1))
done
echo "Service did not advertise SSH-2.0-$VERSION (last banner: ${got:-none}). No rollback on staging; inspect with: docker compose logs $SERVICE" >&2
exit 1
