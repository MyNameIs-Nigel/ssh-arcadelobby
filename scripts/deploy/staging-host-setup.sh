#!/bin/sh
# Prepare /srv/ssharcade on the STAGING host and start the staging fleet.
# Runs on the host as root; normally invoked by bootstrap-staging.sh from a
# laptop, which copies this script and the bundle next to each other.
#
#   sudo BULLETIN_OWNER_FINGERPRINT=SHA256:... sh staging-host-setup.sh BUNDLE_DIR
#
# BUNDLE_DIR holds docker-compose.yml (deploy/staging/), games.toml and
# banner.toml (deploy/staging/banner/). Idempotent: compose and registry are
# refreshed on every run, everything else is created only when missing — keys
# are never regenerated, saves (Docker volumes) are never touched.
#
# Every key here is generated on this host and never leaves it. Nothing from
# production (proxy key, host keys, the farm denylist) belongs on staging.
set -eu
bundle=${1:?Usage: staging-host-setup.sh BUNDLE_DIR}
dir=${COMPOSE_DIR:-/srv/ssharcade}
uid=65532 # the containers' nonroot user

if [ "$(id -u)" -ne 0 ]; then
  echo 'Run as root (sudo).' >&2; exit 1
fi
for f in docker-compose.yml games.toml banner.toml; do
  [ -s "$bundle/$f" ] || { echo "Bundle is missing $f" >&2; exit 1; }
done
docker compose version >/dev/null
command -v ssh-keygen >/dev/null

mkdir -p "$dir"
cd "$dir"
if [ -f docker-compose.yml ] && [ ! -f .ssharcade-staging ]; then
  echo "Refusing: $dir already holds a fleet that is not marked as staging." >&2
  exit 1
fi
# The marker remote-deploy-staging.sh insists on before touching anything.
: > .ssharcade-staging

# Rewritten in place (`cat >`), never replaced, so the single-file games.toml
# bind mount keeps its inode.
cat "$bundle/docker-compose.yml" > docker-compose.yml
cat "$bundle/games.toml" > games.toml
chmod 644 docker-compose.yml games.toml

# Seeded once; after that the host copy is the one to edit (hot-reloaded).
mkdir -p banner
[ -f banner/banner.toml ] || cp "$bundle/banner.toml" banner/banner.toml
chmod 755 banner
chmod 644 banner/banner.toml

keygen() { # path comment
  if [ ! -f "$1" ]; then
    ssh-keygen -q -t ed25519 -N '' -C "$2" -f "$1"
    echo "generated $1"
  fi
}

# The router's proxy key (a Compose secret) and the games' trust file.
mkdir -p secrets
chmod 711 secrets
keygen secrets/proxy_key ssharcade-staging-router
[ -f proxy_keys ] || ssh-keygen -y -f secrets/proxy_key > proxy_keys
rm -f secrets/proxy_key.pub
chown "$uid:$uid" secrets/proxy_key
chmod 400 secrets/proxy_key
chmod 644 proxy_keys

# Per-service SSH host keys, seeded into each data volume on first boot.
mkdir -p private/keys
chmod 711 private private/keys
for svc in router farm moonminer chess bulletin; do
  mkdir -p "private/keys/$svc"
  chmod 711 "private/keys/$svc"
  keygen "private/keys/$svc/ssh_host_key" "ssharcade-staging-$svc"
  rm -f "private/keys/$svc/ssh_host_key.pub"
  chown "$uid:$uid" "private/keys/$svc/ssh_host_key"
  chmod 400 "private/keys/$svc/ssh_host_key"
done

# Farm's moderation directory. Left empty, farm runs on its built-in fixture
# and refuses player-set names; see the compose file for using a staging list.
mkdir -p private/farm
chmod 711 private/farm

# .env: image pins (written by deploys) and the bulletin owner.
touch .env
chmod 600 .env
if [ -n "${BULLETIN_OWNER_FINGERPRINT:-}" ]; then
  case "$BULLETIN_OWNER_FINGERPRINT" in
    SHA256:*) ;;
    *) echo 'BULLETIN_OWNER_FINGERPRINT must look like SHA256:...' >&2; exit 1 ;;
  esac
  tmp=$(mktemp .env.XXXXXX)
  grep -v '^BULLETIN_OWNER_FINGERPRINT=' .env > "$tmp" || true
  printf 'BULLETIN_OWNER_FINGERPRINT=%s\n' "$BULLETIN_OWNER_FINGERPRINT" >> "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" .env
fi
if ! grep -q '^BULLETIN_OWNER_FINGERPRINT=SHA256:' .env; then
  echo 'Set BULLETIN_OWNER_FINGERPRINT (bulletin will not boot without an owner).' >&2
  exit 1
fi
# Compose prefers the shell over .env, and an empty inherited value would
# shadow the owner just written there.
unset BULLETIN_OWNER_FINGERPRINT

docker compose config --quiet
if [ "${SKIP_UP:-}" = 1 ]; then
  echo "Prepared $dir; not starting (SKIP_UP=1)."
  exit 0
fi
# One image at a time: parallel pulls are the memory peak on a 512 MiB host.
COMPOSE_PARALLEL_LIMIT=1 docker compose pull --policy missing
COMPOSE_PARALLEL_LIMIT=1 docker compose up -d --remove-orphans
docker compose ps
