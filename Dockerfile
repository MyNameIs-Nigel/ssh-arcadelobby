# syntax=docker/dockerfile:1

# ---- Build stage: compile a static binary ----------------------------------
FROM --platform=$BUILDPLATFORM golang:1.26.12-alpine3.25 AS build

WORKDIR /src

COPY go.mod go.sum ./
RUN go mod download

COPY . .
ARG TARGETARCH
ARG VERSION=dev
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -trimpath -ldflags="-s -w -X github.com/mynameis-nigel/ssh-arcadelobby/internal/version.Version=${VERSION}" \
        -o /out/ssh-arcadelobby ./cmd/ssh-arcadelobby

RUN mkdir -p /out/data-dir && chown 65532:65532 /out/data-dir

# ---- Litestream: pinned, built from source ----------------------------------
# Upstream's prebuilt image is built against whatever Go patch release was
# current the day that tag shipped, which made it the only thing in this image
# we were not compiling ourselves — and, predictably, the only thing the
# release scan ever found. 0.5.12 shipped Go 1.25.11's stdlib and a grpc /
# x-crypto / x-net set with fixed HIGH advisories against them; `scan
# published image` fails the release on HIGH, so a stale upstream binary was
# holding up deploys of unrelated changes.
#
# Bumping the tag alone did not fix that: 0.5.17 still pinned x/crypto v0.52.0,
# x/net v0.55.0 and grpc v1.82.1. Upstream caught up on those in 0.5.19, but
# the reason to build here stands: it puts litestream on the same toolchain as
# the game binary (so stdlib fixes arrive with the builder bump above, once,
# for both) and lets any transitive bump upstream has not taken yet be
# reviewed as a diff (lz4, as of 0.5.19 — see build/litestream/go.mod).
#
# The version and every transitive checksum live in build/litestream/go.mod
# and go.sum — a build-only module that nothing imports. Nothing is vendored
# and no source is patched; only dependency versions differ from upstream's.
FROM --platform=$BUILDPLATFORM golang:1.26.12-alpine3.25 AS litestream

WORKDIR /litestream

# go.mod/go.sum alone, so the dependency download caches independently of the
# game's source tree — this stage rebuilds only when the pin changes.
COPY build/litestream/go.mod build/litestream/go.sum ./
RUN go mod download

ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -trimpath -ldflags="-s -w" \
        -o /out/litestream github.com/benbjohnson/litestream/cmd/litestream

# ---- Runtime stage ----------------------------------------------------------
FROM alpine:3.25 AS runtime

# apk upgrade: the alpine tag is rebuilt on upstream's schedule, not ours, so
# a fixed package (libcrypto3 3.5.9-r2, say) can sit unshipped for weeks
# while the release scan fails on it. Upgrading here ships the fix with the
# next build.
RUN apk upgrade --no-cache && \
    apk add --no-cache ca-certificates && \
    addgroup -g 65532 nonroot && \
    adduser -D -H -u 65532 -G nonroot nonroot

COPY --from=build /out/ssh-arcadelobby /app/ssh-arcadelobby
COPY --from=build --chown=65532:65532 /out/data-dir /var/lib/arcade
COPY entrypoint.sh /entrypoint.sh
RUN chmod 755 /entrypoint.sh

ENV ARCADE_LISTEN_PORT=2222 \
    ARCADE_HOST_KEY_PATH=/var/lib/arcade/ssh_host_key \
    ARCADE_PROXY_KEY_PATH=/var/lib/arcade/proxy_key \
    ARCADE_GAMES_PATH=/etc/arcade/games.toml \
    ARCADE_BANNER_PATH=/etc/arcade/banner.toml \
    ARCADE_DB_PATH=/var/lib/arcade/arcade.db \
    HOME=/tmp

EXPOSE 2222

VOLUME ["/var/lib/arcade"]

# ---- Staging target: no Litestream ------------------------------------------
# `docker build --target staging`, used only by .github/workflows/staging.yml
# for the ARM64 staging host (ssh-arcadelobby/deploy/staging/). Staging keeps
# its saves on a local volume and never replicates, so this image ships without
# the litestream binary, its config: smaller to pull and
# store on a tiny instance, and nothing in it can reach S3. The entrypoint's
# no-replica path runs the game directly, and refuses to start if a replica URL
# is ever set for an image that cannot replicate.
FROM runtime AS staging

USER nonroot:nonroot

ENTRYPOINT ["/entrypoint.sh"]

# ---- Production target (the default: keep this the LAST stage) ---------------
# Release and CI builds name no --target, so they get this stage: the runtime
# above plus litestream and its config (docs/06 durability pattern).
FROM runtime AS production

COPY --from=litestream /out/litestream /usr/local/bin/litestream
COPY etc/litestream.yml /etc/litestream.yml

USER nonroot:nonroot

ENTRYPOINT ["/entrypoint.sh"]
