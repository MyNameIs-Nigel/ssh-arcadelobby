# Arcade 06 — Fleet Data Durability (Litestream + S3)

**Canonical fleet pattern.** Every game implements this; game repos cite
this file by path. First implementation: `../../ssh-farm/docs/framework/02-store-durability-and-v1-import.md`.
Fleet decision (2026-07): Litestream replication was chosen over managed
Postgres/DynamoDB — it keeps the per-game SQLite architecture unchanged at
near-zero cost while making instance loss a non-event.

## The requirement

**Player progress must survive the loss of the EC2 instance, its EBS
volumes, or the whole AZ.** The instance is disposable; the S3 bucket is
what actually holds the fleet's data. Recovery must be automatic — a fresh
host + `docker compose up -d` restores every game with no manual steps.

## How it works

Each game keeps its single SQLite file (WAL mode, single connection —
already the fleet standard). [Litestream](https://litestream.io) wraps the
game process in its container and continuously streams WAL frames to S3:

```
┌─ game container ────────────────────────────┐
│ entrypoint:                                  │
│  1. restore host key from s3://…/keys/<game>/ (if volume empty)
│  2. litestream restore -if-db-not-exists     │   per-game cadence
│  3. litestream replicate -exec /app/<game> ──┼──► s3://<bucket>/<game>/db
└──────────────────────────────────────────────┘      (versioned bucket)
```

- **RPO** (worst-case loss): per game, from one minute (farm) to a day
  (bulletin) — see [Replication cadence](#replication-cadence). That is the
  loss on an outright crash only: a deploy or restart loses nothing, because
  litestream's final sync on a graceful stop uploads whatever is pending.
- **RTO**: minutes — new instance, compose up, entrypoints self-restore.
- **The game binary needs zero code changes.** Durability is entirely
  container plumbing; the store specs in every repo stand as written.

## Replication cadence

Decided 2026-12. The operator accepts losing up to 30 minutes of play on an
outright instance crash, and up to a day of bulletin posts. Each repo picks
its own point inside that from what its database holds:

| Repo | Upload every | Compaction levels | L0 check | Holds |
| --- | --- | --- | --- | --- |
| `ssh-farm` | 1m | 5m / 1h / 6h | 5m | the game people actually play; autosaves every 30s |
| `ssh-chess` | 5m | 5m / 1h / 6h | 5m | in-progress matches; bot-only and lightly played |
| this repo (router) | 30m | 30m / 2h / 12h | 30m | accounts and alpha-warning acks |
| `ssh-moonminer` | 30m | 30m / 2h / 12h | 30m | rarely played |
| `ssh-bulletin` | 24h | 6h / 12h / 24h | 6h | board posts; daily by the operator's choice |

Every repo snapshots every 24h and keeps 72h of history.

**Where each number lives.** The upload interval is `LITESTREAM_SYNC_INTERVAL`,
defaulted in each repo's `entrypoint.sh` and read by `etc/litestream.yml`; the
restore drills set it to `1s` so they stay fast while running the shipped
config. The level and L0-check intervals are literal in `etc/litestream.yml`.
`deploy/monitoring/replication-check.sh` needs a grace window wider than each
game's upload interval (`GRACE_<game>`). **Change all three together.**

**The upload interval is not what costs money.** Uploads are one PUT per
change, a few thousand a day fleet-wide — about $0.30/mo. What cost money were
litestream 0.5's background timers: it LISTs the bucket on every L0-retention
check (default 15s, two LISTs each) and every compaction pass (default 30s),
whether or not anything changed. At the defaults that was ~15k LIST/day per
database, ~77k/day for the fleet — about $11.50/mo and ~97% of the fleet's S3
request spend in 2026-11, the same for an idle game as a busy one. The timers
above cut that by roughly 90%. They never trade away durability, only how
finely old history can be restored to a point in time.

**Verify after changing any of this.** Cost Explorer grouped by `OPERATION`
for `Requests-Tier1` shows ListBucket and PutObject separately; it lags a day.

## Bucket layout & AWS setup (one-time)

```
s3://<org>-ssharcade-data/
  farm/db/…            litestream generations per game
  moonminer/db/…
  router/db/…          lobby SQLite (alpha-warning acks, account touch)
  keys/farm/           host keys (historical; no longer written or read)
  keys/moonminer/
  keys/router/         router host key + proxy key backup
  private/farm/        the farm denylist — host state that is in no repo, so
                       the bucket is its only durable copy (ssh-farm §5.5)
  archive/…            retired-game DB archives (e.g. idlefarmer at cutover)
```

> **Superseded 2026-09-08 — `mc` and `MC_HOST_s3` are gone.** The containers no
> longer carry any AWS credential. SSH host keys are host state, mounted
> read-only from `/srv/ssharcade/private/keys/<service>/ssh_host_key` exactly
> like the proxy key and the denylist; the entrypoint seeds the data volume from
> that mount when the volume has none. The `keys/` objects below remain as
> historical backups and are still valid, but nothing writes them any more —
> host state is backed up from the host with the EC2 instance role. See
> `../deploy/README.md` for the current provisioning and backup procedure.

`private/` is deliberately outside every `keys/` prefix. This mattered when the
containers carried a `keys/*`-scoped static credential and could not reach
`private/` at all. They now carry no credential of any kind, which is strictly
better: the separation is enforced by the containers having no S3 access rather
than by the scope of a key they hold.

- **Versioning ON**, SSE-S3 encryption, block public access.
- Lifecycle: litestream keeps 72h of point-in-time history
  (`snapshot.retention: 72h`, top level of `etc/litestream.yml`). Until
  2026-12 it was written as `retention: 72h` under the replica, where
  litestream 0.5 ignores it, so the real window was the 24h default. Bucket
  lifecycle expires noncurrent versions after 30 d as
  belt-and-braces. **Suspend that rule during any migration or rollout
  window** — noncurrent versions are the undo button precisely when a change
  is in flight.
- **Restore needs `s3:GetBucketLocation`, not just read access.** Replication
  works without it whenever `LITESTREAM_S3_REGION` is set on the write path,
  so a bucket can replicate perfectly for months and still fail the first
  command of a real recovery. Grant it on the bucket, and pass
  `-e LITESTREAM_S3_REGION=<region>` to any manual `litestream restore` or it
  fails confusingly.
- **IAM**: the EC2 instance profile gets one policy — `Get/Put/List/Delete`
  scoped to this bucket only. **No AWS keys in compose files or images**;
  the SDK inside litestream picks up the instance role automatically.
- Region = the instance's region (no cross-region latency; S3's 11-nines
  is the durability story).

## Container pattern (each game's Dockerfile)

- Final stage: `alpine:3` (not distroless — the entrypoint needs `sh`, and
  litestream ships as a static binary to copy in). Keep the rest of the
  hardening: non-root uid, `read_only: true`, writable volume + `/tmp`
  only. This supersedes the "distroless" line in earlier fleet docs; the
  tradeoff (a shell exists in the image) is accepted for a dependable
  restore path.
- `entrypoint.sh` (~15 lines, per game):
  1. if `$<GAME>_HOST_KEY_PATH` missing and `keys/<game>/` has one →
     download; if present locally and absent in S3 → upload (first boot).
  2. `litestream restore -if-db-not-exists -if-replica-exists $DB_PATH`
  3. `exec litestream replicate -exec "/app/<game>" $DB_PATH $LITESTREAM_REPLICA_URL`
- **Dev mode**: when `LITESTREAM_REPLICA_URL` is unset, skip straight to
  `exec /app/<game>` with a loud log line — local dev and CI must never
  require AWS credentials. Local durability testing uses MinIO
  (`ssh-farm/docs/tests/02` owns the drill scripts).
- Pin the litestream version in `build/litestream/go.mod` (built from
  source by the Dockerfile's litestream stage); upgrade deliberately.

## Rules

1. **One SQLite file per game holds all persistent state.** Anything else
   a game wants to keep must go in the DB or explicitly into `keys/`-style
   one-time objects — never loose files on the volume.
2. **The volume is a cache now.** Fast local writes, but deleting it must
   always be recoverable from the bucket (that's the kill drill).
3. **Restores are drilled, not assumed.** Quarterly: restore each game's
   live generation to a scratch container, `PRAGMA integrity_check` +
   decode-every-save, record observed RPO/RTO. The drill script lives in
   ssh-farm and is reused fleet-wide.
4. **Watch the replica age — and watch the right prefix.** In litestream
   v0.5's LTX layout, `<game>/db/` holds compaction tiers (`db/0002`,
   `db/0003`, `db/0009`) written on a *timer*, whether or not anything
   replicated. Raw WAL lands only in `db/0000/`. A check that reads the newest
   object under `<game>/db/` will therefore report a game healthy while its
   replication has been dead for hours — the exact false negative that matters
   most. Observed 2026-09-06: chess's last real WAL write was 19:37:58Z and a
   compaction object landed at 00:00:01Z with no writes in between.

   Watching `db/0000/` alone just swaps that for a false positive, since a
   quiet game legitimately writes nothing for hours and a check that cries wolf
   gets muted. Alert on the conjunction instead: **the game's DB changed AND no
   new `db/0000/` object followed it**. That is failure mode 1 and nothing
   else.

5. **A game that cannot replicate must not serve.** Every entrypoint has a
   dev-mode fall-through that runs the binary with no replication when
   `LITESTREAM_REPLICA_URL` is unset — correct for local dev and CI, which must
   never need AWS credentials, and the single most dangerous failure in the
   fleet in production: the game serves normally while nothing is backed up,
   and it stays silent until someone needs a restore. Production sets
   `<GAME>_REQUIRE_REPLICATION=true`, which turns that fall-through into a
   crash loop noticed in seconds. This is fleet-wide and not optional.
6. **Archives on retirement.** A decommissioned game's final DB goes to
   `archive/<game>/<date>/` before its volume is removed (see the
   idlefarmer cutover, `../../ssh-farm/docs/framework/03`).

## Per-repo responsibilities

| Repo | Owns |
| --- | --- |
| this repo (`deploy/`) | bucket name/env wiring in compose, instance-profile documentation, `keys/router/` for host+proxy keys, `router/db/` Litestream replica for lobby SQLite |
| `ssh-farm` | first game implementation: Dockerfile/entrypoint pattern, MinIO drill scripts (`framework/02`, `tests/02`) |
| `ssh-moonminer` | adopts the same Dockerfile/entrypoint pattern (its `framework/04` references this doc) |

## Cost

Storage is negligible: small SQLite files, a few GB with history. Requests
are the bill, and almost all of it is LIST calls made by litestream's own
timers, not uploads — see [Replication cadence](#replication-cadence). At
litestream's defaults that was ~$11.50/mo in 2026-11; with the cadence above
it should be ~$1–2/mo for the whole fleet.

## Acceptance criteria (fleet-level)

- [ ] Kill drill passes for every game: `docker kill` + volume delete +
  `up -d` → all saves back, measured loss ≤ autosave interval.
- [ ] Fresh-host drill: new instance from scratch, compose up → every
  game serves its restored data and host keys (no SSH host-key warnings
  through the router).
- [ ] No AWS credentials appear in any repo, image, or compose file
  (instance role only); dev runs everywhere with no credentials.
- [ ] Quarterly drill runbook exists and has been executed once for real.
