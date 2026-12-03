# Mealie on the HomeLab

Production Mealie for the importer: Docker Compose, SQLite, data in a bind mount, LAN only.
Decisions and measurements: [docs/FINDINGS.md](../docs/FINDINGS.md) §2 and §4.

## Deploy

On the HomeLab host, as a user in the `docker` group (no sudo needed):

```bash
mkdir -p ~/recipe-mealie/data
# copy deployment/compose.yaml to ~/recipe-mealie/compose.yaml
# copy deployment/.env.example to ~/recipe-mealie/.env (chmod 600) for a new deployment; set:
#   MEALIE_BIND_ADDR=<homelab-ip>    the LAN address (give the host a DHCP reservation first)
#   MEALIE_BASE_URL=http://<homelab-ip>:9925
#   MEALIE_PUID / MEALIE_PGID       from `id -u` / `id -g`
cd ~/recipe-mealie
docker compose --env-file .env config --quiet     # validate
docker compose --env-file .env pull mealie
docker compose --env-file .env up -d mealie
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
docker compose --env-file .env stop mealie
tar -czf ~/recipe-mealie-backup-$(date +%Y%m%d).tar.gz data compose.yaml   # SQLite: copy with Mealie stopped
# bump the image tag in deployment/compose.yaml in the repository (reviewed change), copy it to ~/recipe-mealie
docker compose --env-file .env pull mealie
docker compose --env-file .env up -d mealie
docker inspect -f '{{.State.Health.Status}}' recipe-mealie   # migrations can take a minute
curl -s http://<homelab-ip>:9925/api/app/about     # the new version
```

Then open a recipe and run `recipe doctor` and `recipe storage` from the main computer: the doctor warns about a
version the importer's publisher was not verified on. Rollback: stop, restore `data` and `compose.yaml` from the
archive, `up -d`.

## Nightly backups

`deployment/backup.sh` stops Mealie and the inbox if running, archives `data/` and `inbox/data/` (if present)
with `compose.yaml` and `.env`, then starts and checks the services it stopped. Stopping both writers gives
consistent SQLite copies with the existing backup tools and no extra packages. The script keeps the newest
14 archives and needs no sudo or Mealie token. Install it on the HomeLab:

```bash
cp deployment/backup.sh ~/recipe-mealie/backup.sh && chmod 700 ~/recipe-mealie/backup.sh
( crontab -l 2>/dev/null; echo '17 3 * * * $HOME/recipe-mealie/backup.sh >> $HOME/recipe-mealie-backups/backup.log 2>&1' ) | crontab -
```

Archives go to `~/recipe-mealie-backups/mealie-<UTC time>.tar.gz` (directory 700, files 600), one log line per run in
`backup.log`. Settings: `MEALIE_DIR`, `MEALIE_BACKUP_DIR`, `MEALIE_BACKUP_KEEP`. The archives contain secrets (API
tokens in the database and the inbox worker token in `.env`): keep every copy private. They stay on the HomeLab's
disk until an off-box copy is set up, so they protect against mistakes and bad upgrades, not yet against losing that disk.

## Restore

```bash
cd ~/recipe-mealie
docker compose --env-file .env stop mealie
mv data data.before-restore                      # keep until the restore is checked
tar -xzf ~/recipe-mealie-backups/mealie-<UTC time>.tar.gz data
docker compose --env-file .env up -d mealie
docker inspect -f '{{.State.Health.Status}}' recipe-mealie   # wait for "healthy"
```

Check: log in, open a recipe, and run `recipe storage` from the main computer (the importer's token keeps working,
since users and secrets are restored too). Then remove `data.before-restore`.

## Inbox

The inbox accepts YouTube links from home devices and holds them in its own SQLite queue. The PC worker polls
the inbox and publishes to Mealie. The inbox has no Mealie credentials and keeps accepting links if Mealie is down.
**There is no browser login: anyone on the home LAN can change the queue. Never forward the inbox port or bind it to a wildcard address.**

### First start

1. Copy `deployment/compose.yaml` and `deployment/backup.sh` from a checkout of the release tag or its
   GitHub-generated source archive to `~/recipe-mealie/`. Add the inbox settings from `deployment/.env.example`
   to the existing private `.env`:
   - `MEALIE_BIND_ADDR` selects the interface for both services. `INBOX_PORT` defaults to `9926`.
   - `INBOX_ALLOWED_HOSTS` is required. List the exact Host values the browsers and PC worker will use,
     separated by commas: e.g. `<homelab-ip>:9926,homelab.local:9926`. Include the published port if it is
     in the URL; omit the scheme and path. Requests to other names receive `421`, except `GET /healthz`.
   - Generate `INBOX_WORKER_TOKEN` with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Use
     that same value for `RECIPE_INBOX_TOKEN` on the PC. `INBOX_MEALIE_URL` defaults to `http://mealie:9000`
     for the unauthenticated status probe; keep `MEALIE_BASE_URL` set to Mealie's browser-facing URL.
2. From a checkout that has the release tag, copy precisely these four source files. `sources.py` requires
   `prompt_budget.py`; all four run without additional Python packages. Create `inbox/data` as the deploying
   user; `MEALIE_PUID` and `MEALIE_PGID` must match the directory's owner and group.

   ```bash
   release_tag='<release-tag>'
   mkdir -p ~/recipe-mealie/inbox/{app,data}
   git archive "$release_tag" importer/__init__.py importer/sources.py \
     importer/prompt_budget.py importer/inbox_server.py | tar -xf - -C ~/recipe-mealie/inbox/app
   cd ~/recipe-mealie
   docker compose --env-file .env config --quiet
   docker compose --env-file .env up -d inbox
   ```

3. Check `docker compose --env-file .env ps inbox` for `healthy`, then open `http://<homelab-ip>:9926/`.
   `curl -fsS -o /dev/null http://<homelab-ip>:9926/healthz` checks for HTTP 200 with no response body.
   `ss -ltn 'sport = :9926'` should list only the chosen bind address. Use the configured port if different.
   `docker compose --env-file .env logs --tail 50 inbox` shows the Docker logs (three 1 MB files),
   including request method, path without query, and status.

### Upgrade and rollback

Run `~/recipe-mealie/backup.sh` and check its result before upgrading. Keep the archive and record the
currently deployed release tag; the archive holds data and configuration, while the tag supplies the source.
Stop the inbox with `docker compose --env-file .env stop inbox`, copy the reviewed Compose file and four
source files from the new release, apply any `.env` changes, then run `docker compose --env-file .env up -d inbox`.
Check health and the queue. Stopping first ensures the bind-mounted Python source is reloaded even when the
Compose configuration is unchanged.

To roll back, stop the inbox again, move `inbox/data` aside, and extract the matching archive's `inbox/data`
from `~/recipe-mealie`. For example:

```bash
cd ~/recipe-mealie
docker compose --env-file .env stop inbox
mv inbox/data inbox/data.before-restore
tar -xzf ~/recipe-mealie-backups/mealie-'<UTC timestamp>'.tar.gz inbox/data
# Restore the previous release's four source files and corresponding inbox Compose/.env settings.
docker compose --env-file .env up -d inbox
```

Verify health and the restored jobs before removing the saved copy. Backups made before the inbox was installed
have no `inbox/data` to restore. Leave Mealie's `data/` alone when restoring only the inbox.
