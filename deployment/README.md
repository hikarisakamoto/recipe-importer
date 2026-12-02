# Mealie on the HomeLab

Production Mealie for the importer: Docker Compose, SQLite, data in a bind mount, LAN only.
Decisions and measurements: [docs/FINDINGS.md](../docs/FINDINGS.md) §2 and §4.

## Deploy

On the HomeLab host, as a user in the `docker` group (no sudo needed):

```bash
mkdir -p ~/recipe-mealie/data
# copy deployment/compose.yaml to ~/recipe-mealie/compose.yaml
# copy deployment/.env.example to ~/recipe-mealie/.env (chmod 600) and set:
#   MEALIE_BIND_ADDR=<homelab-ip>    the LAN address (give the host a DHCP reservation first)
#   MEALIE_BASE_URL=http://<homelab-ip>:9925
#   MEALIE_PUID / MEALIE_PGID       from `id -u` / `id -g`
cd ~/recipe-mealie
docker compose --env-file .env config --quiet     # validate
docker compose --env-file .env pull
docker compose --env-file .env up -d
docker inspect -f '{{.State.Health.Status}}' recipe-mealie   # wait for "healthy"
```

Exposure: the port is published on the LAN address only. Docker-published ports bypass ufw, so the bind address is
the real control; do not forward the port on the router and do not bind to `0.0.0.0`. Check on the HomeLab, then
from the main computer:

```bash
ss -ltn 'sport = :9925'                            # Local Address <homelab-ip>:9925 only
curl -s http://<homelab-ip>:9925/api/app/about     # version, "allowSignup": false
```

The whole LAN and firewall model, and what to do after a network change (router, subnet or HomeLab address):
[README, Network and firewall](../README.md#network-and-firewall).

## First start (in the browser, immediately)

1. Log in with Mealie's documented default admin (`changeme@example.com` / `MyPassword`) and change the email and
   password at once: until then anyone on the LAN can log in as admin.
2. Admin > Users > Create user: a dedicated **non-admin** importer user with **User can organize group data** on
   (needed to create missing units and foods); management and invitation off.
3. Log in as that user > Profile > API tokens: create a token and put it into the importer's env file
   (`RECIPE_MEALIE_TOKEN`, see the main README). The token is a secret: never commit or share it.

Verify from the main computer: `recipe doctor` shows the Mealie and Mealie user lines as `OK` (version v3.31.x, the
token works, a non-admin user who may organize group data), and `recipe storage` lists 0 imported recipes on a fresh
instance.

## Watch for advisories and releases

Mealie has had many security fixes (v3.31.0 fixed 21 advisories). Watch the upstream repository
(`mealie-recipes/mealie` on GitHub: Watch > Custom > Releases and Security alerts, or the releases Atom feed) and
read each release's notes before upgrading. Upgrade promptly when a release fixes an advisory.

## Upgrade with a backup

```bash
cd ~/recipe-mealie
docker compose --env-file .env stop
tar -czf ~/recipe-mealie-backup-$(date +%Y%m%d).tar.gz data compose.yaml   # SQLite: copy with Mealie stopped
# bump the image tag in deployment/compose.yaml in the repository (reviewed change), copy it to ~/recipe-mealie
docker compose --env-file .env pull
docker compose --env-file .env up -d
docker inspect -f '{{.State.Health.Status}}' recipe-mealie   # migrations can take a minute
curl -s http://<homelab-ip>:9925/api/app/about     # the new version
```

Then open a recipe and run `recipe doctor` and `recipe storage` from the main computer: the doctor warns about a
version the importer's publisher was not verified on. Rollback: stop, restore `data` and `compose.yaml` from the
archive, `up -d`.

## Nightly backups

`deployment/backup.sh` stops Mealie for a few seconds, archives `data/` (SQLite database, images, secrets) with
`compose.yaml` and `.env`, starts Mealie again, waits for the health check and keeps the newest 14 archives. It needs
no sudo and no Mealie token. Install it once on the HomeLab:

```bash
cp deployment/backup.sh ~/recipe-mealie/backup.sh && chmod 700 ~/recipe-mealie/backup.sh
( crontab -l 2>/dev/null; echo '17 3 * * * $HOME/recipe-mealie/backup.sh >> $HOME/recipe-mealie-backups/backup.log 2>&1' ) | crontab -
```

Archives go to `~/recipe-mealie-backups/mealie-<UTC time>.tar.gz` (directory 700, files 600), one log line per run in
`backup.log`. Settings: `MEALIE_DIR`, `MEALIE_BACKUP_DIR`, `MEALIE_BACKUP_KEEP`. The archives contain secrets (API
tokens in the database): keep every copy private. They stay on the HomeLab's disk until an off-box copy is set up, so
they protect against mistakes and bad upgrades, not yet against losing that disk.

## Restore

```bash
cd ~/recipe-mealie
docker compose --env-file .env stop
mv data data.before-restore                      # keep until the restore is checked
tar -xzf ~/recipe-mealie-backups/mealie-<UTC time>.tar.gz data
docker compose --env-file .env up -d
docker inspect -f '{{.State.Health.Status}}' recipe-mealie   # wait for "healthy"
```

Check: log in, open a recipe, and run `recipe storage` from the main computer (the importer's token keeps working,
since users and secrets are restored too). Then remove `data.before-restore`.
