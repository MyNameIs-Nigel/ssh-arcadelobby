"""Summarize a recorder export as Markdown (Python 3.9+, no dependencies)."""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta
import math
from pathlib import Path
import re
from statistics import mean, median

from recorder import CONTAINER_COLUMNS, HOST_COLUMNS, PLAYER_COLUMNS


MIB = 1024 ** 2
KIB = 1024
TIME_FIELDS = {"timestamp_utc", "started_at", "snapshot_utc"}
RATE_FIELDS = {"cpu_percent", "rx_bytes_per_second", "tx_bytes_per_second"}
TEXT_FIELDS = {"project", "service", "name", "container_id", "scope", "game_id", "status"}


def parse_value(field, value):
    if field in TEXT_FIELDS:
        return value
    if not value and field not in {"timestamp_utc", "started_at"}:
        return None
    if field in TIME_FIELDS:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        # Docker emits up to nine fractional digits. Python 3.9 accepts six.
        value = re.sub(r"\.(\d+)(?=[+-])", lambda match: "." + match[1][:6].ljust(6, "0"), value)
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() != timedelta(0):
            raise ValueError(f"{field} must be a UTC timestamp")
        return timestamp
    number = float(value) if field in RATE_FIELDS else int(value)
    if number < 0 or (field in RATE_FIELDS and not math.isfinite(number)):
        raise ValueError(f"{field} must be finite and nonnegative")
    return number


def read_samples(directory, filename, columns, identity=()):
    path = directory / filename
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source, strict=True)
        if reader.fieldnames is None or not set(columns).issubset(reader.fieldnames):
            raise ValueError(f"{path}: missing recorder columns")
        rows = []
        seen = set()
        try:
            for raw in reader:
                if None in raw or None in raw.values():
                    raise ValueError("wrong number of CSV fields")
                row = {field: parse_value(field, raw[field]) for field in columns}
                key = (row["timestamp_utc"], *(row[field] for field in identity))
                if key in seen:
                    raise ValueError("duplicate sample")
                seen.add(key)
                rows.append(row)
        except (ValueError, csv.Error) as error:
            raise ValueError(f"{path}:{reader.line_num}: {error}") from error
    return sorted(rows, key=lambda row: row["timestamp_utc"])


def values(rows, field):
    return [row[field] for row in rows if row[field] is not None]


def percentile_95(samples):
    ordered = sorted(samples)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def metric(rows, field, unit=1):
    samples = values(rows, field)
    if not samples:
        return "— (0)"
    return f"{percentile_95(samples) / unit:,.2f} / {max(samples) / unit:,.2f} ({len(samples):,})"


def lowest(rows, field):
    measured = [row for row in rows if row[field] is not None]
    if not measured:
        return "—"
    row = min(measured, key=lambda row: row[field])
    return f'{row[field] / MIB:,.1f} MiB at {utc(row["timestamp_utc"])}'


def utc(timestamp):
    return timestamp.isoformat(timespec="seconds").replace("+00:00", "Z")


def markdown_cell(value):
    return value.replace("|", r"\|").replace("\n", " ").replace("\r", " ")


def make_report(host, players, containers, interval):
    all_rows = host + players + containers
    if not all_rows:
        raise ValueError("no observations in the three CSV files")
    first = min(row["timestamp_utc"] for row in all_rows)
    last = max(row["timestamp_utc"] for row in all_rows)
    span = last - first
    lines = [
        "# Fleet capacity report", "",
        f"Observed window **{utc(first)} to {utc(last)}**",
        f"(**{span.total_seconds() / 3600:.2f} hours** of a 168-hour week).", "",
        f"CSV rows **{len(host):,} host**, **{len(players):,} player** and "
        f"**{len(containers):,} container**.", "",
        "## Host and sampling", "",
    ]
    gaps = [
        (current["timestamp_utc"] - previous["timestamp_utc"]).total_seconds()
        for previous, current in zip(host, host[1:])
    ]
    if gaps:
        long_gaps = sum(gap > 1.5 * interval for gap in gaps)
        lines.append(
            f"- Host samples were {median(gaps):.2f} s apart at the median and "
            f"{max(gaps):.2f} s apart at most. {long_gaps:,} gaps exceeded "
            f"{1.5 * interval:g} s (expected interval {interval:g} s)."
        )
    total = values(host, "memory_total_bytes")
    if total:
        lines.append(f"- Host RAM at the last reported measurement was {total[-1] / MIB:,.1f} MiB.")
    lines.append(f'- Lowest available RAM was {lowest(host, "memory_available_bytes")}.')
    swap = values(host, "swap_total_bytes")
    if swap and max(swap) == 0:
        lines.append("- No swap was configured in the recorded samples.")
    elif swap:
        lines.append(f'- Lowest free swap was {lowest(host, "swap_free_bytes")}.')
    else:
        lines.append("- Swap totals were unavailable.")

    lines.extend([
        "", "## Player demand", "",
        "Counts describe concurrent Lobby-observed players and sessions. "
        "Averages are over online samples with recorded counts.", "",
        "| Scope | Status samples | Player samples | Avg players | Peak players | Peak time (UTC) | Avg sessions | Peak sessions |",
        "| --- | --- | ---: | ---: | ---: | --- | ---: | ---: |",
    ])
    scopes = defaultdict(list)
    for row in players:
        scopes[(row["scope"], row["game_id"])].append(row)
    for (scope, game), rows in sorted(scopes.items()):
        status = ", ".join(f"{name} {count:,}" for name, count in sorted(Counter(
            row["status"] for row in rows
        ).items()))
        online = [row for row in rows if row["status"] == "online"]
        counted = [row for row in online if row["players"] is not None]
        sessions = values(online, "sessions")
        avg_players = peak_players = peak_time = avg_sessions = peak_sessions = "—"
        if counted:
            peak = max(counted, key=lambda row: row["players"])
            avg_players = f'{mean(values(counted, "players")):,.2f}'
            peak_players = f'{peak["players"]:,}'
            peak_time = utc(peak["timestamp_utc"])
        if sessions:
            avg_sessions, peak_sessions = f"{mean(sessions):,.2f}", f"{max(sessions):,}"
        lines.append(
            f"| {markdown_cell(game or scope)} | {markdown_cell(status)} | {len(counted):,} "
            f"| {avg_players} | {peak_players} | {peak_time} | {avg_sessions} | {peak_sessions} |"
        )
    age = [
        (row["timestamp_utc"] - row["snapshot_utc"]).total_seconds()
        for row in scopes[("arcade", "")] if row["snapshot_utc"] is not None
    ]
    if age:
        lines.extend(["", f"Arcade snapshot age was {median(age):.2f} s at the median and "
                      f"{max(age):.2f} s at most."])
        if min(age) < 0:
            lines.append(f"{sum(value < 0 for value in age):,} snapshots were dated after their sample.")

    lines.extend([
        "", "## Container utilization", "",
        "Each metric shows **p95 / peak (measured samples)**. Blank measurements are "
        "excluded. CPU is a percentage of one core. Network includes private traffic.", "",
        "| Container | Rows | CPU % | Working set MiB | Memory usage MiB | Peak limit MiB | RX KiB/s | TX KiB/s |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    by_name = defaultdict(list)
    for row in containers:
        by_name[row["name"]].append(row)
    for name, rows in sorted(by_name.items()):
        limits = values(rows, "memory_limit_bytes")
        limit = f"{max(limits) / MIB:,.1f}" if limits else "—"
        lines.append(
            f"| {markdown_cell(name)} | {len(rows):,} | {metric(rows, 'cpu_percent')} "
            f"| {metric(rows, 'memory_working_set_bytes', MIB)} "
            f"| {metric(rows, 'memory_usage_bytes', MIB)} | {limit} "
            f"| {metric(rows, 'rx_bytes_per_second', KIB)} "
            f"| {metric(rows, 'tx_bytes_per_second', KIB)} |"
        )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory containing the three recorder CSVs")
    parser.add_argument("--interval", type=int, default=30, help="expected sample interval in seconds")
    args = parser.parse_args()
    if args.interval <= 0:
        parser.error("--interval must be positive")
    try:
        host = read_samples(args.directory, "host.csv", HOST_COLUMNS)
        players = read_samples(args.directory, "players.csv", PLAYER_COLUMNS, ("scope", "game_id"))
        containers = read_samples(args.directory, "containers.csv", CONTAINER_COLUMNS, ("container_id",))
        print(make_report(host, players, containers, args.interval))
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
