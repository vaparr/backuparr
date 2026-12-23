# backuparr

Back up Unraid docker appdata and the flash drive: copy each container's appdata while it runs, stop it briefly to
copy what changed, start it again, then optionally archive and upload.

Needs Python 3.11 or later on Unraid, for example from the plugin
[Python 3 for UNRAID](https://forums.unraid.net/topic/175402-plugin-python-3-for-unraid-611/); no other packages. Run
`backuparr.sh`, which checks that and starts the program in `backuparr/`. `user.script.sh` is an example for the User
Scripts plugin.

| Flag | Meaning |
|---|---|
| `-b path` | Backup location (default `/mnt/user/backup`) |
| `-n docker` | Only back up this container, and those linked to it by `depends_on` (no flash backup, `-r`, archive check or Gatus result; `-o` still uploads the whole backup location) |
| `-a` | Archive each backup to `Docker/<name>/Archive/<name>-<date>.tgz`, and check one app's archive per run |
| `-i` | With `-a`: no new archive when nothing changed since the last one |
| `-y days` | Days to keep archives and flash zips (default 3); wins over `[defaults]` |
| `-r days` | Delete the backup folder of a removed container once nothing in it is newer than this |
| `-o remote` | Mirror archives, flash zips and settings with `rclone sync` (not the `Live` copies) |
| `-s` | Skip the upload |
| `-d` | Dry run |
| `-c` | Only create `backuparr.toml` |
| `-u` | Run from User Scripts: Unraid notifications, less output |
| `-v` | Verbose |

Exit code: 0 fine, 1 finished with errors, 255 stopped early. A container that backuparr stopped is started again in
every case.

## What is backed up

The whole `appdata/<folder>` of each container: the folder with the container's name, or else the one it mounts. A
folder that several containers use is backed up once per run: with the container named after the folder if there is one,
else with the first of them in the order of Unraid's Docker page. The others get no new archives (their older ones stay
until you delete them), and `--restore` takes the name of the container it was backed up with. Logs,
caches, temporary, pid, lock and sample files are left out for every app (the lists are in `backuparr/backup.py`).

## Settings

`backuparr.toml` in the backup location lists only the exceptions:

```toml
[defaults]
stop_timeout = 30   # seconds before docker kills the container
keep_days = 7       # the -y flag overrides this
keep_weeks = 4
keep_months = 6

[flash]             # the flash zips, where they should differ from the defaults
keep_days = 3

[check]             # the nightly archive check (with -a)
max_gb = 5          # skip archives bigger than this; 0 = no limit (default)
# enabled = false   # turn it off

[gatus]             # optional: result of each full run, for an external endpoint with a heartbeat
url = "http://gatus:8080/api/v1/endpoints/unraid_backuparr/external"
token = "..."

[apps.my-app]
backup = false

[apps.qbittorrent]
stop_timeout = 0    # back up without stopping it
force_start = true  # start it afterwards even if it wasn't running

[apps.radarr]
keep_months = 12
exclude = ["MediaCover"]   # rsync patterns

[apps.homeassistant]
depends_on = ["mariadb"]   # containers it needs

[apps.mariadb]             # a database that must keep running: back up a dump instead of its raw files
stop_timeout = 0
exclude = ["databases/"]
pre_backup = "docker exec mariadb sh -c 'mariadb-dump -uroot -p\"$MYSQL_ROOT_PASSWORD\" --all-databases --single-transaction > /config/all-databases.sql'"
```

**`depends_on`** is for an app and its database: a copy of one doesn't fit a copy of the other from a later moment, and
the app shouldn't run while its database is stopped. They are backed up as a group: everything is copied while it runs;
the apps are stopped, then the database; the database is copied and started, then the apps. An app with
`stop_timeout = 0` still keeps running, with a warning. To restore such an app, restore its database too, with the same
`--date`. A name that doesn't exist, or a circle, stops the run before any container is touched.

**`pre_backup`** is a bash command run before anything of that app is copied or stopped, for example a dump of a
database that shouldn't be stopped (or whose app shouldn't). Write the dump into the app's appdata folder, so it is
copied and archived with the rest. If the command fails, that is an error, and the files are still copied.

An app that isn't listed uses its entry in `presets.toml`, if there is one, and otherwise the defaults. Listing an app
replaces its preset. A mistake in the file stops the run before any container is touched.

**Which archives are kept:** the one that was current on each of the last `keep_days` days, on the last `keep_weeks`
Sundays and at the end of the last `keep_months` months. With `-i` an unchanged app gets no new archive, so its last
one stays for as long as it is the current version on one of those days.

**The archive check:** with `-a`, each full run extracts one app's newest archive into `.scratch` in the backup location
(another app each day) and checks its SQLite databases. For a big app that is a lot of disk work; `max_gb` leaves out
archives above that size, and `enabled = false` turns the check off.

**Uploads** mirror the backup location. `rclone` stops with an error after 100 deletes in one run, so a wiped backup
location doesn't wipe the remote.

## Restoring

```
backuparr.sh -b <location> --restore radarr                      # the newest archive
backuparr.sh -b <location> --restore radarr --date 2026-12-01    # the version of that day
backuparr.sh -b <location> -o <remote> --offsite --restore radarr
backuparr.sh -b <location> --restore radarr --to /mnt/user/temp/radarr   # only extract
```

The archive is extracted first; then the container is stopped, its appdata folder renamed to
`<folder>.before-restore-<time>`, the restored one put in its place, and the container started. Delete the old folder
yourself when all is well. The container has to exist; its settings are in `Docker/<name>/<name>-dockerconfig.json`.
Archives are ordinary `.tgz` files, so `tar` works too.

Each full run with `-a` also extracts one app's newest archive to a scratch folder and has SQLite check its databases,
another app every day.

## Upgrading

Coming from the shell version (`<name>-backup.conf` files)? Read [UPGRADING.md](UPGRADING.md) first. `--version` shows
which version you have; it is also in the first line of each run's log.

## Tests

On Linux, in this folder: `python3 -m unittest`
