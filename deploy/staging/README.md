# Staging fleet

`staging.ssharcade.dev`: one ARM64 EC2 host (sized for a t4g.nano, 512 MiB) that
runs the latest `main` of every repo. Production is unaffected and still
deploys only from published releases (`../README.md`, `docs/releasing.md`).

| | Production | Staging |
| --- | --- | --- |
| Compose file | `deploy/docker-compose.yml` | `deploy/staging/docker-compose.yml` (standalone) |
| Images | multi-arch release images | Dockerfile `staging` target, linux/arm64 only |
| Litestream / S3 | replicated, boot refuses without it | not in the images; no AWS access at all |
| Caddy, player-count API | yes | no |
| Services | router + 4 games + web | router + 4 games |
| Deploy trigger | published `vX.Y.Z` release | CI success on `main` (or manual run) |
| Failed deploy | automatic rollback | fails loudly, no rollback |
| Saves | durable | disposable — may be reset at any time |

## What runs

Five containers: `router` (public on host port 22) and `farm`, `moonminer`,
`chess`, `bulletin` on an internal-only Docker network (no internet egress).
Every game still trusts only the router's proxy key, so identities work exactly
as in production. Farm runs on its built-in fixture denylist unless you
provision a staging list (see the compose file), which means player-set farm
names are refused and generated ones are used.

Limits are sized for 512 MiB: 304 MiB of container `mem_limit`s in total, each
with `GOMEMLIMIT` below its limit and `GOMAXPROCS=1`. Measured idle use on
ARM64 is under 10 MiB per container. `scripts/ci/check-staging.py` enforces the
budget and everything in the table above.

## Images

Each repo's `.github/workflows/staging.yml` runs after its `CI` workflow
succeeds on `main` (or by hand). It builds `--target staging` for linux/arm64,
checks it with `scripts/ci/check-staging-image.sh` (no Litestream inside, boots,
advertises `SSH-2.0-staging.<commit>`), and pushes
`ghcr.io/mynameis-nigel/<repo>:staging` and `:staging-<sha>`. It never touches
`latest`, `production` or `vX.Y.Z`. GHCR packages are public, so the host needs
no registry login.

## One-time setup

### 1. Host

Launch Debian 12/13 ARM64 with `ec2-user-data-deb-arm64.sh` (in the fleet
workspace) as user data. It adds swap, moves admin sshd to port **9922**, and
installs Docker, the compose plugin and the SSM agent. Security group: 22 open
to the world (players), 9922 to your IP only.

### 2. Fleet directory

From this repo, on your laptop:

```bash
scripts/deploy/bootstrap-staging.sh admin@staging.ssharcade.dev ~/.ssh/id_ed25519.pub
```

The public key's owner becomes the Bulletin owner (only its SHA256 fingerprint
is sent). The script copies the compose file, `deploy/games.toml`, the staging
banner and `scripts/deploy/staging-host-setup.sh` to the host. It then runs the
setup with sudo, which:

- creates `/srv/ssharcade` with the `.ssharcade-staging` marker that every
  staging deploy checks for,
- generates a fresh proxy key and per-service host keys **on the host**,
- writes `.env` (Bulletin owner; deploys add image pins), and
- pulls the `:staging` images one at a time and starts the fleet.

Re-running it is safe. Compose and registry are refreshed, and keys, `.env`,
the banner and saves are kept. `SSH_PORT` overrides 9922, and `SKIP_UP=1`
prepares the host without starting anything. Never copy production state
(proxy key, host keys, the real farm denylist) to this host.

### 3. GitHub → AWS (you configure this)

In **each** of the five repos, create a `staging` environment with these
variables:

| Variable | Value |
| --- | --- |
| `STAGING_DEPLOY_ROLE` | IAM role ARN in the staging account |
| `STAGING_INSTANCE_ID` | the staging instance ID |
| `STAGING_AWS_REGION` | its region |

The role is assumed through GitHub OIDC. Trust
`repo:MyNameIs-Nigel/<repo>:environment:staging` and allow `ssm:SendCommand`
(on `AWS-RunShellScript` and the staging instance) and
`ssm:GetCommandInvocation`. The instance needs an instance profile with
`AmazonSSMManagedInstanceCore`, and nothing else: no S3. These variable names
are deliberately not the production `ARCADE_*` ones. Environment variables fall
back to repository variables, so a shared name could aim staging at production.
Until all three are set, the workflow still publishes images and skips the
deploy with a notice.

## Deploys

`scripts/deploy/remote-deploy-staging.sh` runs on the host via SSM. It refuses
any host without the staging marker. It pulls the digest, pins it in `.env`,
restarts that one service, and waits for `SSH-2.0-staging.<commit>`, then
prunes unused images to save disk. A router deploy also rewrites
`docker-compose.yml` and `games.toml` from this repo and converges every
service on them.

There is no rollback. If a deploy fails, the workflow goes red and the new
container stays up for inspection:

```bash
ssh -p 9922 admin@staging.ssharcade.dev
cd /srv/ssharcade && sudo docker compose ps && sudo docker compose logs --tail 100 farm
```

(`/srv/ssharcade` and its `.env` are root-owned, so compose needs sudo there.)

Fix it with the next merge, or re-run an earlier `Staging` workflow run. To pin
an image by hand, set `<SERVICE>_IMAGE=ghcr.io/...@sha256:...` in `.env`, then
run `sudo docker compose up -d <service>`.

## Resetting

```bash
sudo docker compose down -v   # deletes every staging save; keys in private/ are kept
sudo docker compose up -d
```

`free -m`, `docker stats --no-stream` and `docker system df` are the numbers to
watch on a nano.
