#!/bin/sh
# Bootstrap (or refresh) the staging host from a laptop, over admin SSH.
#
#   scripts/deploy/bootstrap-staging.sh admin@staging.ssharcade.dev ~/.ssh/id_ed25519.pub
#
# The second argument is the PUBLIC key whose owner becomes the bulletin's
# owner (only its SHA256 fingerprint is sent). Omit it on later runs to keep the
# owner already in the host's .env. SSH_PORT defaults to 9922, the admin port
# ec2-user-data-deb-arm64.sh moves sshd to (22 belongs to the router).
#
# Copies deploy/staging/docker-compose.yml, deploy/games.toml, the staging
# banner and staging-host-setup.sh to a temp dir on the host and runs the setup
# script there with sudo. All keys are generated on the host itself.
# SKIP_UP=1 prepares the host without pulling or starting anything.
set -eu
host=${1:?Usage: bootstrap-staging.sh USER@HOST [OWNER_PUBLIC_KEY]}
owner_key=${2:-}
port=${SSH_PORT:-9922}
root=$(cd "$(dirname "$0")/../.." && pwd)

fingerprint=''
if [ -n "$owner_key" ]; then
  case "$owner_key" in
    *.pub) ;;
    *) echo 'Pass the PUBLIC key (*.pub), never a private key.' >&2; exit 1 ;;
  esac
  fingerprint=$(ssh-keygen -lf "$owner_key" | awk '{print $2}')
fi

bundle=$(mktemp -d)
trap 'rm -rf "$bundle"' EXIT
cp "$root/deploy/staging/docker-compose.yml" "$root/deploy/games.toml" \
  "$root/deploy/staging/banner/banner.toml" "$root/scripts/deploy/staging-host-setup.sh" "$bundle/"

# shellcheck disable=SC2016 # expanded on the remote host
remote='set -eu
d=$(mktemp -d)
trap "rm -rf \"\$d\"" EXIT
tar -xzf - -C "$d"
sudo BULLETIN_OWNER_FINGERPRINT="$1" SKIP_UP="$2" sh "$d/staging-host-setup.sh" "$d"'
skip=${SKIP_UP:-}
case "$skip" in '' | 1) ;; *) echo 'SKIP_UP must be 1 or unset' >&2; exit 1 ;; esac
# Both values are passed as positional args inside single quotes, so their
# character set must not be able to break out of them.
case "$fingerprint" in
  '') ;;
  SHA256:*[!A-Za-z0-9+/=]* | SHA256:) echo "Unexpected fingerprint format: $fingerprint" >&2; exit 1 ;;
  SHA256:*) ;;
  *) echo "Unexpected fingerprint format: $fingerprint" >&2; exit 1 ;;
esac
tar -C "$bundle" -czf - . |
  ssh -p "$port" "$host" "sh -c '$remote' sh '$fingerprint' '$skip'"
