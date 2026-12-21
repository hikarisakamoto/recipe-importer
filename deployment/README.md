# Mealie on the HomeLab

Production Mealie for the importer: Docker Compose, SQLite, data in a bind mount, LAN only.
Decisions and measurements: [docs/FINDINGS.md](../docs/FINDINGS.md) §2 and §4.

## Deploy

On the HomeLab host, as a user in the `docker` group (no sudo needed), create the data directory:

```bash
mkdir -p ~/recipe-mealie/data
```

Copy `deployment/compose.yaml` to `~/recipe-mealie/compose.yaml`. For a new deployment, copy
`deployment/.env.example` to `~/recipe-mealie/.env` (`chmod 600`) and set:

- `MEALIE_BIND_ADDR=<homelab-ip>`: the LAN address (give the host a DHCP reservation first)
- `MEALIE_BASE_URL=http://<homelab-ip>:9925`
- `MEALIE_PUID` / `MEALIE_PGID`: from `id -u` / `id -g`

`config --quiet` validates the files; repeat the last command until it prints `healthy`:

```bash
cd ~/recipe-mealie
docker compose --env-file .env config --quiet
docker compose --env-file .env pull mealie
docker compose --env-file .env up -d mealie
docker inspect -f '{{.State.Health.Status}}' recipe-mealie
```

Exposure: the port is published on the LAN address only. Docker-published ports bypass ufw, so the bind address is
the real control; do not forward the port on the router and do not bind to `0.0.0.0`. Check on the HomeLab that
`ss` lists the Local Address `<homelab-ip>:9925` only, then from the main computer that `curl` shows the version and
`"allowSignup": false`:

```bash
ss -ltn 'sport = :9925'
curl -s http://<homelab-ip>:9925/api/app/about
```

The whole LAN and firewall model, and what to do after a network change (router, subnet or HomeLab address):
[README, Network and firewall](../README.md#network-and-firewall).

## Record the deployed release

Whenever a release's files are copied to the HomeLab (`compose.yaml`, the backup scripts, the inbox source), write
that release's commit to `~/recipe-mealie/REVISION`, so that the host itself says which release it runs. From a
checkout that has the tag:

```bash
git -C <checkout> rev-parse '<tag>^{commit}' | ssh <user>@<homelab-ip> 'cat > recipe-mealie/REVISION'
```

The file names one release. After a partial update (the backup script alone, say), write it only once every
deployed file matches that release.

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

Copy SQLite with Mealie stopped:

```bash
cd ~/recipe-mealie
docker compose --env-file .env stop mealie
tar -czf ~/recipe-mealie-backup-$(date +%Y%m%d).tar.gz data compose.yaml
```

Bump the image tag in `deployment/compose.yaml` in the repository (a reviewed change) and copy the file to
`~/recipe-mealie`. After the start, migrations can take a minute: repeat `docker inspect` until it prints `healthy`;
`curl` then shows the new version.

```bash
cd ~/recipe-mealie
docker compose --env-file .env pull mealie
docker compose --env-file .env up -d mealie
docker inspect -f '{{.State.Health.Status}}' recipe-mealie
curl -s http://<homelab-ip>:9925/api/app/about
```

Then open a recipe and run `recipe doctor` and `recipe storage` from the main computer: the doctor warns about a
version the importer's publisher was not verified on. Rollback: stop, restore `data` and `compose.yaml` from the
archive, `up -d`.

## Nightly backups

`deployment/backup.sh` stops Mealie and the inbox if running, archives `data/` and `inbox/data/` (if present)
with `compose.yaml` and `.env`, then starts and checks the services it stopped. Stopping both writers gives
consistent SQLite copies with the existing backup tools and no extra packages. The script keeps the newest
14 archives and needs no sudo or Mealie token; it needs `flock` and `setsid` (util-linux).

Install or update it on the HomeLab from the release tag. Install the script first, then the cron lines: the
nightly backup, and a recovery at boot ([Interrupted backups](#interrupted-backups)). Do not do this while the
nightly run may be running (03:17 UTC, about a minute). Versions up to v0.3.0 take no lock, so a run of the new
script beside one of them is not held back.

1. **The script.** On the workstation, take the file from the release tag `<tag>` in a checkout that has it, note
   its SHA-256, and copy it to the HomeLab beside the running script. It comes from your own checkout, so the
   HomeLab needs no access to GitHub.

   ```bash
   git -C <checkout> show <tag>:deployment/backup.sh > /tmp/backup.sh.new && sha256sum /tmp/backup.sh.new
   scp /tmp/backup.sh.new <user>@<homelab-ip>:recipe-mealie/backup.sh.new
   ```

   On the HomeLab, keep the old copy, check the new one against that SHA-256 (`<sha256>` below), and rename it into
   place. Never copy over the file: the shell reads a script while it runs it, and cron may be running it. An
   existing `backup.sh.previous` is never overwritten, so running this again keeps the undo; delete it once you keep
   the new version. `sha256sum -c` prints `backup.sh.new: OK`; on a mismatch nothing is replaced. Run again after
   the rename, it prints `backup.sh.new: FAILED open or read`: the new script is already in place.

   ```bash
   cd ~/recipe-mealie &&
     { [ -e backup.sh.previous ] || [ ! -e backup.sh ] || cp -p backup.sh backup.sh.previous; } &&
     echo '<sha256>  backup.sh.new' | sha256sum -c - &&
     chmod 700 backup.sh.new && mv -f backup.sh.new backup.sh
   ```

2. **The cron lines.** Save the crontab first, and add only the lines that are missing. The saved copy is also the
   undo. It is written under a temporary name, renamed once `crontab -l` has worked, and removed if it fails: then
   nothing is changed and no copy is saved. The commands do nothing while an earlier `~/crontab.before-backup`
   exists, so the undo is never overwritten; delete it once it is no longer needed. The new crontab is written to
   `~/crontab.with-backup`, a name of this step's own. The last command lists only the added lines. A user who has
   no crontab yet (the commands then print `no crontab for <user>` and change nothing) runs
   `: > ~/crontab.before-backup`, then the same commands without the first three lines.

   ```bash
   [ ! -e ~/crontab.before-backup ] &&
     { crontab -l > ~/crontab.before-backup.tmp || { rm -f ~/crontab.before-backup.tmp; false; }; } &&
     mv -f ~/crontab.before-backup.tmp ~/crontab.before-backup &&
     { cat ~/crontab.before-backup
       grep -qF 'recipe-mealie/backup.sh >>' ~/crontab.before-backup ||
         echo '17 3 * * * $HOME/recipe-mealie/backup.sh >> $HOME/recipe-mealie-backups/backup.log 2>&1'
       grep -qF 'backup.sh --recover' ~/crontab.before-backup ||
         echo '@reboot $HOME/recipe-mealie/backup.sh --recover >> $HOME/recipe-mealie-backups/backup.log 2>&1'
     } > ~/crontab.with-backup &&
     crontab ~/crontab.with-backup && crontab -l | diff ~/crontab.before-backup -
   ```

3. **Check** that `--recover` does nothing. The checksum (the same `<sha256>`) makes sure the new script is in
   place: a version up to v0.3.0 ignores `--recover` and would run a full backup, with Mealie and the inbox stopped
   for about 45 s. This prints `backup.sh: OK` and `0`; `backup.sh: FAILED`, a `WARNING` line from `sha256sum` and
   `1` mean step 1 is not done, and nothing ran.

   ```bash
   cd ~/recipe-mealie && echo '<sha256>  backup.sh' | sha256sum -c - && ./backup.sh --recover; echo $?
   ```

   A backup run by hand stops Mealie and the inbox for about 45 s; otherwise check the next nightly line in
   `backup.log`.

**Undo**, in the reverse order:

1. With the new script still in place (the checksum checks it), start what an interrupted backup may have left
   stopped. This prints `backup.sh: OK` and `no marker`. If it starts something, Compose's progress lines and a
   `backup: recovered: started …` line come between them. `backup.sh: FAILED` (and a `WARNING` line) means the new
   script is not in place, so there is no marker: go on with step 2.

   ```bash
   cd ~/recipe-mealie && echo '<sha256>  backup.sh' | sha256sum -c - && ./backup.sh --recover &&
     [ ! -e ~/recipe-mealie-backups/.restart-needed ] && echo no marker
   ```

2. Restore the cron lines: `crontab ~/crontab.before-backup && rm -f ~/crontab.with-backup`.
3. Restore the script: `cd ~/recipe-mealie && mv -f backup.sh.previous backup.sh`.

Restore the cron lines first because a version up to v0.3.0 ignores `--recover`: at boot it would run a full backup.

Archives go to `~/recipe-mealie-backups/mealie-<UTC time>.tar.gz` (directory 700, files 600). A completed run ends
`backup.log` with one line: `<end> backup mealie-<start>.tar.gz <n> KiB; kept <n>; mealie healthy; inbox healthy`.
The line names only the services the run started again.

- **The inbox already stopped when the backup began:** the line ends `kept <n>; mealie healthy`.
- **Neither service running:** the line ends `kept <n>`.

Tools that read this line must allow for that.

Settings: `MEALIE_DIR`, `MEALIE_BACKUP_DIR`, `MEALIE_BACKUP_KEEP`, and `MEALIE_BACKUP_WAIT` (default 600 s, see
below). Give both cron lines the same settings. The archives contain secrets (API tokens in the database and the
inbox worker token in `.env`): keep every copy private. On the HomeLab's disk they protect against mistakes and bad
upgrades. To survive losing that disk, also [copy them to an external disk](#copy-to-an-external-disk).

### Interrupted backups

The backup starts again only the services it stopped; a service that was already stopped stays stopped.

- **Marker:** before it stops anything, the backup writes the names of those services to
  `~/recipe-mealie-backups/.restart-needed`. It deletes the marker once they run again.
- **TERM, HUP or INT** (a hang-up, Ctrl-C, or a stop that signals the job): the run starts the services again and
  exits with status 143, 129 or 130. A further signal does not cut that restart short. Instead of the completion
  line it logs `backup: error: ended by TERM; started mealie inbox again`.
- **A signal or an error after the restart** (during the health check, before the completion line): the archive is
  complete and the services run, so nothing starts again. Instead of the completion line the run logs
  `backup: error: ended by TERM after the copy; mealie-<start>.tar.gz is complete; started mealie inbox again, health
  not reported` and exits with the signal's status (or the error's).
- **A kill, or a shutdown during the run:** the services stay stopped and the marker stays. At shutdown, nothing
  signals cron's jobs before the last TERM and KILL to every process, when Docker has already stopped; after the
  boot Docker's `unless-stopped` does not start a container that was stopped by hand. A kill during the restart
  does not stop its Compose command, which runs in a session of its own: what it starts runs, and the marker stays.
  - **After the boot,** `backup.sh --recover` stops, then starts what the marker lists. The stop finishes one that
    Docker may still be doing for a run killed moments before (a listed service that runs is restarted). It waits
    up to `MEALIE_BACKUP_WAIT` (and up to about 12 s more for its last check) for Docker to answer, then logs
    `backup: recovered: started …`. If Docker does not answer, or the stop or start fails, it logs an error, exits
    with status 1 and keeps the marker.
  - **Without a boot,** the next nightly backup starts them after its copy, and logs that it does.
  - **To keep such a service stopped,** delete the marker.
- **One run at a time:** a second run waits up to `MEALIE_BACKUP_WAIT` for the first one, then gives up with exit
  status 75 without stopping anything. `--recover` does nothing while a backup runs. The lock is held on file
  descriptor 8 of `~/recipe-mealie`. A wrapper's own lock on another descriptor stays held until the backup ends.

`--recover` prints nothing when there is no marker. To remove the `@reboot` line, first check that there is no
marker.

## Copy to an external disk

`deployment/backup-copy.sh` copies the finished archives to a private directory on an external disk attached to
the HomeLab. It runs from its own cron line, so `backup.sh`, its schedule and the services' downtime do not change.
A disk in the same machine protects against losing the internal disk, not against losing the whole HomeLab (fire,
theft); for that, keep a second copy away from the HomeLab.

An administrator prepares the disk once (with sudo; the script never does this):

- An ext4 filesystem, mounted by UUID at a fixed mountpoint such as `/mnt/<disk>` (e.g. an fstab entry with
  `nofail`, so that booting does not wait for a missing disk). Another Linux filesystem with owners and permissions
  also works if `stat` and `findmnt` report the same device numbers for it; btrfs subvolumes do not.
- The mountpoint directory underneath stays owned by root and not writable by the deploying user, so nothing can
  be written there while the disk is absent.
- With the disk mounted, a dedicated directory on it, owned by the deploying user, mode 700:
  `install -d -m 700 -o <user> -g <user> /mnt/<disk>/recipe-mealie-backups`.
- As the deploying user, `findmnt -n -o UUID --mountpoint /mnt/<disk>` prints the filesystem's UUID.

Install the script next to `backup.sh`:

```bash
cp deployment/backup-copy.sh ~/recipe-mealie/backup-copy.sh && chmod 700 ~/recipe-mealie/backup-copy.sh
```

Then add a cron line 30 minutes after the backup, the same way as the backup's cron lines: the crontab is saved
first to `~/crontab.before-copy` (the undo), the line is added only if it is missing, and nothing changes if
`crontab -l` fails. The commands do nothing while an earlier `~/crontab.before-copy` exists. The last command lists
only the added line. A user who has no crontab yet runs `: > ~/crontab.before-copy`, then the same commands without
the first three lines. Undo: `crontab ~/crontab.before-copy && rm -f ~/crontab.with-copy`.

```bash
[ ! -e ~/crontab.before-copy ] &&
  { crontab -l > ~/crontab.before-copy.tmp || { rm -f ~/crontab.before-copy.tmp; false; }; } &&
  mv -f ~/crontab.before-copy.tmp ~/crontab.before-copy &&
  { cat ~/crontab.before-copy
    grep -qF 'recipe-mealie/backup-copy.sh' ~/crontab.before-copy ||
      echo '47 3 * * * MEALIE_COPY_SOURCE=$HOME/recipe-mealie-backups MEALIE_COPY_MOUNT=/mnt/<disk> MEALIE_COPY_UUID=<filesystem-uuid> MEALIE_COPY_DEST=/mnt/<disk>/recipe-mealie-backups $HOME/recipe-mealie/backup-copy.sh >> $HOME/recipe-mealie-backups/backup-copy.log 2>&1'
  } > ~/crontab.with-copy &&
  crontab ~/crontab.with-copy && crontab -l | diff ~/crontab.before-copy -
```

| Setting | Meaning |
|---|---|
| `MEALIE_COPY_SOURCE` | Directory written by `backup.sh` (its `MEALIE_BACKUP_DIR`) |
| `MEALIE_COPY_MOUNT` | Exact mountpoint, as `findmnt` prints it |
| `MEALIE_COPY_UUID` | Expected filesystem UUID at that mountpoint |
| `MEALIE_COPY_DEST` | Dedicated directory on that filesystem |
| `MEALIE_COPY_KEEP` | Copies to keep (default 14) |

Each run:

1. Locks the source directory, so runs never overlap; another run waits up to an hour, then reports an error.
2. Copies and deletes nothing unless the filesystem with the expected UUID is mounted at exactly that mountpoint
   and differs from `/` and from the source, and the destination already exists on it, belongs to the deploying
   user and has no group or other permissions. The script never creates the destination, and works from inside it
   so that writes cannot fall through to the root disk if the disk disappears.
3. Copies each finished `mealie-<UTC time>.tar.gz` among the newest 14 (`MEALIE_COPY_KEEP`) that is missing
   from the disk, newest first, to a partial file in the destination with mode 600 (set explicitly, so a default
   ACL on the directory cannot widen it). It flushes the file to the disk, compares its SHA-256 with the source and
   reads the archive back, then publishes it by renaming it, next to a private
   `mealie-<UTC time>.tar.gz.sha256` checksum file in `sha256sum -c` format.
4. Reads every other copy among the newest 14 back from the disk and checks its SHA-256: against the source while
   `backup.sh` still keeps the archive, otherwise against its checksum file, which must be exactly one
   `<SHA-256>  <file name>` line. The copy and its checksum file must belong to the deploying user and have no group
   or other permissions. A copy that fails any check is reported and left alone. A copy without a checksum file
   (e.g. copied by hand) is adopted only if it passes the same checks as a new copy.
5. Only if everything succeeded and the same disk is still mounted, deletes older copies with their checksum files,
   and checksum files left without their archive. It deletes only the deploying user's files; partial files of
   interrupted runs are removed at the start.

Each run therefore reads every kept copy back from the disk; on a slow USB link this takes longer as archives grow.

Each run appends to `backup-copy.log` on the HomeLab's own disk: one line
`ok: copied …, verified …, pruned …; kept …, newest …`, or `error: …` lines and a non-zero exit status.
After an error (disk absent, wrong disk, failed check), the next run catches up from the archives `backup.sh`
still keeps, so an absence longer than 14 days leaves gaps. After connecting the disk, run the cron command
once by hand and check the log.

The copies contain the same secrets as the archives: keep the disk private, and encrypt a disk that is stored
elsewhere.

## Restore

Keep `data.before-restore` until the restore is checked; repeat `docker inspect` until it prints `healthy`:

```bash
cd ~/recipe-mealie
docker compose --env-file .env stop mealie
mv data data.before-restore
tar -xzf ~/recipe-mealie-backups/mealie-<UTC time>.tar.gz data
docker compose --env-file .env up -d mealie
docker inspect -f '{{.State.Health.Status}}' recipe-mealie
```

Check: log in, open a recipe, and run `recipe storage` from the main computer (the importer's token keeps working,
since users and secrets are restored too). Then remove `data.before-restore`.

To restore from the external disk, check the copy first (`sha256sum -c` prints the archive's name and `OK`), then
use its path in the `tar` command:

```bash
cd /mnt/<disk>/recipe-mealie-backups && sha256sum -c mealie-<UTC time>.tar.gz.sha256
```

## Inbox

The inbox accepts YouTube links from home devices and holds them in its own SQLite queue. When a job is due it
signals the PC ([Start signal](#start-signal)); the PC worker then pulls the jobs from the inbox and publishes to
Mealie. The inbox has no Mealie credentials and keeps accepting links if Mealie is down.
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

### Start signal

The PC runs nothing of the importer until the inbox signals it
([ADR 0011](../docs/decisions/0011-inbox-worker-on-demand.md)). Set the PC's address and the port of its
`recipe-inbox.socket` in `.env`, then recreate the inbox (`docker compose --env-file .env up -d inbox`):

```dotenv
INBOX_WORKER_START=<pc-ip>:9927
```

- While a job is due, the inbox is not paused and no job is running, the inbox opens a TCP connection to that
  address and closes it, sending nothing. It tries again every `INBOX_WORKER_START_INTERVAL` seconds (default 300)
  and stops after `INBOX_WORKER_START_TRIES` tries (default 6). Queue video, Run now, Retry and Resume signal at
  once and start a new round. So does a restart of the inbox, if a job is due.
- The page's **Start signal** line shows the state: `idle`, `tried 2 of 6`, `stopped after 6 tries … Press Run now
  to try again`, each with the time and result of the last try. `the PC answered` means the PC accepted the
  connection; `no answer` means it was refused or timed out after 3 seconds (PC off or asleep, socket not enabled,
  firewall rule missing, wrong address). `docker compose --env-file .env logs inbox` has one line per try.
- Without `INBOX_WORKER_START` there is no such line and the inbox never connects to the PC: due jobs wait until
  `recipe inbox` is run there.
- The signal has no authentication. On the PC, allow port 9927 from the HomeLab's address only
  ([README, Network and firewall](../README.md#network-and-firewall)); the PC's units are in
  [README, Set up the inbox](../README.md#set-up-the-inbox). To check the path from the HomeLab, if `nc` is
  installed: `nc -z -w 3 <pc-ip> 9927; echo $?` prints `0` when the PC accepts the connection. That starts one
  worker run, which exits at once when nothing is due.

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
```

Restore the previous release's four source files and the matching inbox Compose and `.env` settings, then start the
inbox:

```bash
cd ~/recipe-mealie
docker compose --env-file .env up -d inbox
```

Verify health and the restored jobs before removing the saved copy. Backups made before the inbox was installed
have no `inbox/data` to restore. Leave Mealie's `data/` alone when restoring only the inbox.
