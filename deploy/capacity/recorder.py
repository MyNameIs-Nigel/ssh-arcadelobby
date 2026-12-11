"""Record Docker utilization and host memory to local CSV files."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import signal
import socket
import sys
from threading import Event
import time


CONTAINER_COLUMNS = (
    "timestamp_utc", "project", "service", "name", "container_id", "started_at",
    "cpu_percent", "memory_working_set_bytes", "memory_usage_bytes", "memory_limit_bytes",
    "rx_bytes", "tx_bytes", "rx_bytes_per_second", "tx_bytes_per_second",
)
HOST_COLUMNS = (
    "timestamp_utc", "memory_total_bytes", "memory_available_bytes",
    "swap_total_bytes", "swap_free_bytes",
)
PLAYER_COLUMNS = (
    "timestamp_utc", "snapshot_utc", "scope", "game_id", "status", "players", "sessions",
)


class DockerConnection(HTTPConnection):
    def connect(self):
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.settimeout(self.timeout)
            sock.connect("/var/run/docker.sock")
        except OSError:
            sock.close()
            raise
        self.sock = sock


def docker_get(operation, container_id=None):
    if operation == "list" and container_id is None:
        path = "/containers/json"
    else:
        if not isinstance(container_id, str) or not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise ValueError("Expected a full Docker container ID")
        if operation == "stats":
            path = f"/containers/{container_id}/stats?stream=false&one-shot=true"
        elif operation == "inspect":
            path = f"/containers/{container_id}/json"
        else:
            raise ValueError("Unsupported Docker API operation")

    connection = DockerConnection("localhost", timeout=3)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f"Docker GET {path} returned HTTP {response.status}")
        return json.load(response)
    finally:
        connection.close()


@dataclass
class Counters:
    timestamp: float
    started_at: str
    cpu_ns: int | None
    networks: dict

    def rates(self, previous):
        if previous is None or previous.started_at != self.started_at:
            return None, None, None

        elapsed = self.timestamp - previous.timestamp
        cpu = None
        if self.cpu_ns is not None and previous.cpu_ns is not None:
            if self.cpu_ns >= previous.cpu_ns:
                cpu = round((self.cpu_ns - previous.cpu_ns) / (elapsed * 1e9) * 100, 3)

        if not self.networks or self.networks.keys() != previous.networks.keys():
            return cpu, None, None
        deltas = [
            [interface[key] - previous.networks[name][key] for name, interface in self.networks.items()]
            for key in ("rx_bytes", "tx_bytes")
        ]
        rx, tx = [
            round(sum(values) / elapsed, 3) if min(values) >= 0 else None
            for values in deltas
        ]
        return cpu, rx, tx


def container_sample(container, previous):
    container_id = container["Id"]
    stats = docker_get("stats", container_id)
    observed = time.monotonic()
    state = docker_get("inspect", container_id)["State"]
    timestamp = stats.get("read", "")
    started_at = state["StartedAt"]
    if not state["Running"] or not timestamp:
        return None
    # The engine uses UTC RFC3339 timestamps. Parse them so differing
    # fractional-second precision does not affect the ordering.
    if datetime.fromisoformat(timestamp) < datetime.fromisoformat(started_at):
        return None

    network = stats.get("networks") or {}
    counters = Counters(
        observed, started_at,
        stats.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage"),
        network,
    )
    cpu, rx_rate, tx_rate = counters.rates(previous.get(container_id))
    memory = stats.get("memory_stats") or {}
    usage = memory.get("usage")
    detail = memory.get("stats") or {}
    inactive = detail.get("total_inactive_file", detail.get("inactive_file", 0))
    working_set = usage
    if usage is not None and 0 <= inactive < usage:
        working_set -= inactive
    labels = container.get("Labels") or {}
    names = container.get("Names") or []
    return counters, (
        timestamp, labels.get("com.docker.compose.project"), labels.get("com.docker.compose.service"),
        names[0].lstrip("/") if names else container_id[:12], container_id, started_at,
        cpu, working_set, usage, memory.get("limit"),
        sum(interface["rx_bytes"] for interface in network.values()) if network else None,
        sum(interface["tx_bytes"] for interface in network.values()) if network else None,
        rx_rate, tx_rate,
    )


def host_sample():
    fields = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")
    memory = {}
    for line in Path("/host-meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in fields:
            memory[key] = int(value.split()[0]) * 1024
    return (datetime.now(timezone.utc).isoformat(), *(memory.get(key) for key in fields))


def player_samples(now):
    timestamp = now.isoformat()
    try:
        snapshot = json.loads(Path("/arcade-stats/players.json").read_text())
        updated_at = snapshot["updated_at"]
        interval = snapshot["interval_seconds"]
        age = (now - datetime.fromisoformat(updated_at)).total_seconds()
        if snapshot["version"] != 1 or interval <= 0:
            raise ValueError("unsupported player snapshot")
        if age > 3 * interval:
            return [(timestamp, updated_at, "arcade", None, "stale", None, None)]
        if not snapshot["online"]:
            return [(timestamp, updated_at, "arcade", None, "offline", None, None)]
        return [
            (timestamp, updated_at, "arcade", None, "online", snapshot["players"], snapshot["sessions"]),
            (timestamp, updated_at, "lobby", None, "online", snapshot["in_lobby"], None),
            *(
                (timestamp, updated_at, "game", game["id"], game["status"], game["players"], None)
                for game in snapshot["games"]
            ),
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return [(timestamp, None, "arcade", None, "unavailable", None, None)]


def capture(directory, interval, deadline, stop):
    previous = {}
    with (
        (directory / "containers.csv").open("a", newline="") as containers_file,
        (directory / "host.csv").open("a", newline="") as host_file,
        (directory / "players.csv").open("a", newline="") as players_file,
    ):
        containers_csv = csv.writer(containers_file)
        host_csv = csv.writer(host_file)
        players_csv = csv.writer(players_file)
        if containers_file.tell() == 0:
            containers_csv.writerow(CONTAINER_COLUMNS)
        if host_file.tell() == 0:
            host_csv.writerow(HOST_COLUMNS)
        if players_file.tell() == 0:
            players_csv.writerow(PLAYER_COLUMNS)

        while not stop.is_set() and time.time() < deadline:
            cycle_started = time.monotonic()
            host_csv.writerow(host_sample())
            host_file.flush()
            players_csv.writerows(player_samples(datetime.now(timezone.utc)))
            players_file.flush()
            try:
                containers = docker_get("list")
            except (OSError, HTTPException, ValueError) as error:
                print(f"Container list unavailable: {error}", file=sys.stderr)
                containers = None

            if containers is not None:
                current = {}
                for container in containers:
                    if stop.is_set():
                        break
                    try:
                        sample = container_sample(container, previous)
                    except (OSError, HTTPException, ValueError, KeyError) as error:
                        print(f"Container sample unavailable: {error}", file=sys.stderr)
                        continue
                    if sample is not None:
                        counters, row = sample
                        current[container["Id"]] = counters
                        containers_csv.writerow(row)
                previous = current
            containers_file.flush()
            remaining = min(interval - (time.monotonic() - cycle_started), deadline - time.time())
            stop.wait(max(0, remaining))


def main():
    run = os.environ.get("CAPACITY_RUN", "week")
    interval = int(os.environ.get("CAPACITY_INTERVAL_SECONDS", "30"))
    duration = int(os.environ.get("CAPACITY_DURATION_SECONDS", "604800"))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run) or min(interval, duration) < 1:
        raise SystemExit("Use a run name of up to 64 letters, digits, underscores or hyphens and positive seconds.")

    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    directory = Path("/metrics") / run
    directory.mkdir(exist_ok=True)
    with (directory / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"Run {run} already has a recorder.") from None
        started_file = directory / ".started"
        if not started_file.exists():
            pending = directory / ".started.tmp"
            pending.write_text(str(time.time()))
            pending.replace(started_file)
        deadline = float(started_file.read_text()) + duration
        print(f"Run {run} ends at {datetime.fromtimestamp(deadline, timezone.utc).isoformat()}")
        capture(directory, interval, deadline, stop)
        print("Recording stopped." if stop.is_set() else "Recording complete.")


if __name__ == "__main__":
    main()
