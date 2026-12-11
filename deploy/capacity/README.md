# Fleet capacity recording

Copy this directory to `/srv/ssharcade/capacity` on the Linux fleet host. The
recorder is a separate Compose project. It samples all running containers on
this Docker daemon, including itself, without joining either fleet network or
publishing ports. It uses the existing Lobby player-count volume read-only.

```sh
cd /srv/ssharcade/capacity
docker compose up -d
docker compose logs recorder
```

The defaults are one sample every 30 seconds for seven days. The recorder
stops when the run ends and leaves the files in its Docker volume. Its start
time survives a container recreation. If the host or Docker daemon restarts,
run `docker compose up -d` again to resume within the original time window.
Use a new `CAPACITY_RUN` name for a new capture. Set these in this directory's
`.env` or in the environment when starting the recorder.

| Setting | Default | Use |
| --- | --- | --- |
| `CAPACITY_RUN` | `week` | Directory name for this capture |
| `CAPACITY_INTERVAL_SECONDS` | `30` | Use 5 seconds for a shorter staging load test |
| `CAPACITY_DURATION_SECONDS` | `604800` | Elapsed seconds from the first start |
| `CAPACITY_PLAYER_VOLUME` | `ssharcade_arcade-stats` | Change if the fleet uses a different Compose project name |

The recorder sends GET requests over the local Docker socket. Access to the
socket grants Docker daemon privileges even with a read-only mount. Run only
the trusted recorder source and image on the host.

## Export the capture

```sh
docker compose cp recorder:/metrics/week ./week
```

You can export while recording or after it exits. Match the path to your run
name. `docker compose stop recorder` stops early. Keep the stopped container
until export. Removing the project's volumes deletes the recorded files.

- `containers.csv` includes the container ID and Compose service, CPU as a
  percentage of one core, Docker's cache-adjusted memory, total cgroup memory
  and memory limit, and received and sent bytes and bytes per second. CPU and
  network rates start on the second observation and reset when the container
  restarts. Network rates are blank when Docker has no interface counters,
  the interfaces change, or the corresponding counters reset. Rates include
  private traffic between containers. Separate container observations in the
  same sampling cycle can have slightly different timestamps.
- `host.csv` records Linux host total and available memory and total and free
  swap. Check the lowest available memory during busy periods and compare
  CloudWatch CPU utilization and CPU credits over the same time window.
- `players.csv` records aggregate connected players and sessions through the
  Lobby, unique players in the menu, and unique players in each game. Use the
  arcade row for the total. A player can appear in multiple rows, and direct
  connections bypassing the Lobby are outside these counts. Stale, offline,
  and unavailable snapshots have blank counts so they are distinguishable
  from a quiet but online arcade.

All timestamps are UTC. Use the player and host sample timestamps to line up
resource usage with demand. The player snapshot timestamp shows how recently
the Lobby published its counts.

## Report on an export

Run with Python 3.11 or newer. The report reads the three CSVs in the
export directory and writes Markdown to standard output.

```sh
python3 deploy/capacity/report.py ~/ssharcade/stats/week > /tmp/ssharcade-week.md
```

Pass `--interval` with the recorder's sampling interval if you changed it
from 30 seconds. The report shows the actual observed window, so you can
run it on an in-progress or shortened capture. It flags host sample gaps
longer than 1.5 times the expected interval and reports host memory,
concurrent demand, snapshot age, and utilization by container name.
Container p95 uses the nearest rank among recorded values. Metric sample
counts show how many rows contributed, including when rate counters are
missing. Player averages use online samples with counts, and each scope's
status counts show how many observations it had.
