# Upgrading

## From the shell version to 2.0.0

2.0.0 is a rewrite in Python. The shell version had no version number; it is called 1.x here. Same `backuparr.sh`, same
flags, same backup location. A User Script that pulls `master` on every run switches over by itself on its next run.

### Before

1. **Python 3.11 or later** has to be on the server (check with `python3 --version`). If it isn't, install the plugin
   [Python 3 for UNRAID](https://forums.unraid.net/topic/175402-plugin-python-3-for-unraid-611/) by desertwitch (Unraid
   6.11 or later); its default version will do. Without Python nothing is backed up, and you get an Unraid notification
   saying so.
2. See what will happen, without changing anything. Use a separate clone and your own backup location:

   ```
   git clone https://github.com/vaparr/backuparr.git /tmp/backuparr-2
   bash /tmp/backuparr-2/backuparr.sh -d -b /mnt/user/backup
   ```

   It prints the new settings file it would create, and what it would do for each container.

### What happens on the first run

All `<name>-backup.conf` files are converted into one `backuparr.toml` in the backup location, which is then checked to
give the same settings. The old files stay, but **are no longer read**: change `backuparr.toml` from now on. An old file
that can't be read stops the run before any container is touched. `sample-configs/` became `presets.toml`.

### What works differently

- **More is left out for every app:** `/cache/`, `.cache/`, `tmp/`, `*.tmp` and `__pycache__/`. They also disappear from
  the existing `Live` copies.
- **The whole `appdata/<folder>` is backed up.** The shell version did that only when the folder had the container's
  name; otherwise it took a single mounted folder, such as `appdata/<folder>/config`. For those containers `Live` and
  new archives have one more level. Don't use `--restore` with their older archives: extract those with `--to`, and move
  the files into place yourself.
- **A folder that several containers use is backed up once**, with the container named after it (else the first). The shell version copied and
  archived it for each container. The others' existing archives stay until you delete them.
- **Archives and flash zips are kept by date, not by age:** the ones that were current on each of the last days. Weekly
  and monthly ones can be kept too (`keep_weeks`, `keep_months`).
- **Errors count.** A run with errors ends with a "Backuparr Failed" notification and exit code 1. The shell version
  reported success.
- **The upload stops after 100 deletes** in one run, with an error, so an emptied backup location doesn't empty the
  remote.

### New, and off until you use it

- `depends_on`: back up an app and its database together
- `pre_backup`: run a command, such as a database dump, before an app is backed up
- `-i`: no new archive for an app that didn't change
- `-r days`: delete the backups of removed containers
- `--restore`: put an app back from an archive
- `[gatus]`: report the result of each run

With `-a`, each full run also checks that one app's newest archive can be extracted and its databases are intact
(`[check]` limits or turns this off).
`README.md` explains all of these.

### Going back

The last shell version is commit `5eccc97`. In your User Script, replace the `git reset --hard …` and `git pull …` part
with `git reset --hard 5eccc97`. It reads the old `<name>-backup.conf` files again and ignores `backuparr.toml`.
