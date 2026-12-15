"""Enforce the staging fleet's contract on rendered Compose config.

Usage: check-staging.py COMPOSE_JSON GAMES_TOML

COMPOSE_JSON is `docker compose -f deploy/staging/docker-compose.yml config
--format json`. Staging is a standalone file rather than an overlay on the
production one, so nothing it should never contain (S3, Caddy, the stats API,
extra images) can arrive by inheritance; this check is what keeps it that way.
"""

import importlib.util
import json
from pathlib import Path
import sys
import tomllib

# Service -> (image repository, env prefix). Exactly these, nothing else.
FLEET = {
    "router": ("ssh-arcadelobby", "ARCADE"),
    "farm": ("ssh-farm", "FARM"),
    "moonminer": ("ssh-moonminer", "MOONMINER"),
    "chess": ("ssh-chess", "CHESS"),
    "bulletin": ("ssh-bulletin", "BULLETIN"),
}
REGISTRY = "ghcr.io/mynameis-nigel/"
# t4g.nano: 512 MiB. Leave the rest for the kernel, dockerd, containerd and
# the SSM agent; a staging change that needs more should say so here.
MEMORY_BUDGET = 320 * 1024 * 1024


def fail(message):
    sys.exit(f"staging: {message}")


def size(value):
    """Compose renders byte sizes as strings; GOMEMLIMIT uses Go's units."""
    text = str(value)
    for suffix, scale in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10), ("B", 1)):
        if text.endswith(suffix):
            return int(text[: -len(suffix)]) * scale
    return int(text)


def check_service(name, service, repo, prefix):
    image = service.get("image", "")
    if not image.startswith(REGISTRY + repo + ":") and not image.startswith(REGISTRY + repo + "@"):
        fail(f"{name}: image {image!r} is not {REGISTRY}{repo}")
    if "build" in service:
        fail(f"{name}: staging never builds on the host")
    if service.get("platform") != "linux/arm64":
        fail(f"{name}: platform must be linux/arm64")

    env = {key: str(value) for key, value in (service.get("environment") or {}).items()}
    if any(key.startswith(("LITESTREAM_", "AWS_")) for key in env):
        fail(f"{name}: no LITESTREAM_* or AWS_* settings belong in staging")
    if env.get(f"{prefix}_REQUIRE_REPLICATION") != "false":
        fail(f"{name}: {prefix}_REQUIRE_REPLICATION must be explicitly \"false\"")
    if env.get("ARCADE_STATS_PATH"):
        fail(f"{name}: the player-count API is not part of staging")

    if service.get("read_only") is not True:
        fail(f"{name}: root filesystem must be read-only")
    if "ALL" not in (service.get("cap_drop") or []):
        fail(f"{name}: must drop all capabilities")
    if "no-new-privileges:true" not in (service.get("security_opt") or []):
        fail(f"{name}: must set no-new-privileges")

    if "mem_limit" not in service:
        fail(f"{name}: mem_limit is required on a 512 MiB host")
    limit = size(service["mem_limit"])
    if "GOMEMLIMIT" not in env or size(env["GOMEMLIMIT"]) >= limit:
        fail(f"{name}: GOMEMLIMIT must be set below mem_limit")

    ports = service.get("ports") or []
    if name == "router":
        if [(str(p.get("published")), p.get("target")) for p in ports] != [("22", 2222)]:
            fail("router: must publish exactly host 22 -> container 2222")
    elif ports:
        fail(f"{name}: games are reachable only through the router")
    return limit


def main(compose_path, registry_path):
    raw = Path(compose_path).read_text()
    config = json.loads(raw)
    services = config["services"]

    if set(services) != set(FLEET):
        fail(f"services must be exactly {sorted(FLEET)}, got {sorted(services)}")
    for needle in ("s3://", "caddy", "litestream"):
        if needle in raw.lower():
            fail(f"rendered config mentions {needle!r}")

    total = sum(check_service(name, services[name], *FLEET[name]) for name in FLEET)
    if total > MEMORY_BUDGET:
        fail(f"memory limits total {total >> 20} MiB, budget is {MEMORY_BUDGET >> 20} MiB")

    networks = config.get("networks") or {}
    for name in FLEET:
        if name == "router":
            continue
        for network in services[name]["networks"]:
            if not networks.get(network, {}).get("internal"):
                fail(f"{name}: game network {network!r} must be internal (no egress)")
    if set(config.get("volumes") or {}) != {
        "arcade-router-data", "farm-data", "moonminer-data", "chess-data", "bulletin-data",
    }:
        fail(f"unexpected volumes {sorted(config.get('volumes') or {})}")

    # The same registry <-> Compose consistency check production uses.
    spec = importlib.util.spec_from_file_location("check_fleet", Path(__file__).with_name("check-fleet.py"))
    check_fleet = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check_fleet)
    check_fleet.check_registry(services, tomllib.loads(Path(registry_path).read_text()))

    print(f"staging fleet OK: {len(services)} services, {total >> 20} MiB of limits")


if __name__ == "__main__":
    main(*sys.argv[1:])
