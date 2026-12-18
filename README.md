# backuparr

Back up Unraid docker appdata and the flash drive: copy each container's appdata while it runs, stop it briefly to
copy what changed, start it again, then optionally archive and upload.

Needs Python 3.11 or later on Unraid (a plugin provides it); no other packages. Run `backuparr.sh`, which checks that
and starts the program in `backuparr/`. `user.script.sh` is an example for the User Scripts plugin.

| Flag | Meaning |
|---|---|
| `-b path` | Backup location (default `/mnt/user/backup`) |
| `-n docker` | Only back up this container (no flash backup, no `-r`; `-o` still uploads the whole backup location) |
| `-a` | Archive each backup to `Docker/<name>/Archive/<name>-<date>.tgz` |
| `-i` | With `-a`: no new archive when nothing changed since the last one; the newest archive is always kept |
| `-y days` | Days to keep archives and flash zips (default 3) |
| `-r days` | Delete the backup folder of a removed container once nothing in it is newer than this |
| `-o remote` | Upload archives, flash zips and settings with `rclone sync` (not the `Live` copies) |
| `-s` | Skip the upload |
| `-d` | Dry run |
| `-c` | Only create `backuparr.toml` |
| `-u` | Run from User Scripts: Unraid notifications, less output |
| `-v` | Verbose |

Exit code: 0 fine, 1 finished with errors, 255 stopped early. A container that backuparr stopped is started again in
every case.

## Settings

`backuparr.toml` in the backup location lists only the exceptions:

```toml
[defaults]
stop_timeout = 30   # seconds before docker kills the container
keep_days = 3       # the -y flag overrides this

[apps.my-app]
backup = false

[apps.qbittorrent]
stop_timeout = 0    # back up without stopping it
force_start = true  # start it afterwards even if it wasn't running

[apps.radarr]
keep_days = 7
exclude = ["MediaCover", "cache/", "*.tmp"]   # rsync patterns
```

An app that isn't listed uses its entry in `presets.toml`, if there is one, and otherwise the defaults. Listing an app
replaces its preset. A mistake in the file stops the run before any container is touched.

## Moving from the shell version

Nothing to do: the first run creates `backuparr.toml` from the `<name>-backup.conf` files, then checks that it gives
the same settings. Use `-d` to see the result without writing it. The old files are left in place but no longer read;
you get a warning if one is changed later. A setting backuparr doesn't know is reported, and a file that isn't valid
stops the run.

## Tests

On Linux, in this folder: `python3 -m unittest`
