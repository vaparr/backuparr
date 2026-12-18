"""Back up one container's appdata, and the flash drive."""
import os
import re
import shutil
import time
from pathlib import Path

from . import archives, containers, shell

FLASH_BACKUP = "/usr/local/emhttp/webGui/scripts/flash_backup"

# Never backed up, for any app. Only patterns that fit apps in general and are always safe to lose; the rest belongs in
# the settings of one app. No "cache/" at any depth: that is also a common name for folders with program code.
EXCLUDE = ["profile/lock", "log/", "Log/", "logs/", "Logs/", "*.log", "log.txt", "*.log.*", "*.pid", "*.sample",
           "*.lock", "/lock", "/cache/", ".cache/", "tmp/", "*.tmp", "__pycache__/"]
# Left for the second copy, when the container is stopped: these change while it runs
EXCLUDE_WHILE_RUNNING = ["*.db", "*.xml", "*.dat", "*.dat.old", "*.db-*", "*.ini", "*.conf", "*.json", "*.ejs",
                         "BT_backup/", "databases/", "*.sqlite*"]


def backup_app(name, settings, opts, stopper, report):
    """Copy while it runs, stop it, copy what changed, start it, archive."""
    op, line, started = "[BACKUP DOCKER]", "=" * 65, time.monotonic()
    report.log(f"{line}\nDocker: {name} [Start Time: {time.ctime()}]\n{line}")

    folder = opts.location / "Docker" / name
    live = folder / "Live"
    details, info = containers.inspect(name)
    if not opts.dry_run:
        folder.mkdir(parents=True, exist_ok=True)
        shell.write_atomic(folder / f"{name}-dockerconfig.json", details)

    if not settings.backup:
        report.log(f"{op}: Skipping Docker {name}\n")
        return
    source = containers.pick_source(name, info["Mounts"])
    if source is None or not source.is_dir():
        report.warn(f"Could not find {source or f'a source path for {name}'}\n")
        return
    if not opts.dry_run:
        live.mkdir(exist_ok=True)
        os.utime(live)  # -r reads this as the time of the last backup

    running, timeout = info["State"]["Running"], settings.stop_timeout
    report.log(f"Source Path:  {source}\nDest Path:    {live}\nRunning:      {running}\nStop Timeout: {timeout}\n"
               f"Excludes:     {settings.exclude}\nKeep:         {archives.describe(settings)}\n")

    if running and timeout:
        report.log(f"{op}: RSYNC RUN 1 - before docker stop")
        if rsync(source, live, EXCLUDE + EXCLUDE_WHILE_RUNNING + settings.exclude, opts):
            report.warn(f"{op}: RSYNC RUN 1 failed")
        stopper.stop(name, timeout)
    else:
        report.log(f"{op}: Not stopping: running is {running}, timeout is {timeout}")

    report.log(f"{op}: RSYNC RUN 2 - after docker stop")
    rc = rsync(source, live, EXCLUDE + settings.exclude, opts, "--delete", "--delete-excluded")
    if rc == 24:  # normal for an app that keeps running
        report.warn(f"{op}: RSYNC RUN 2: some source files vanished during the copy")
    elif rc:
        report.error(f"{op}: RSYNC RUN 2 failed for {name}")

    if settings.force_start or (running and timeout) or containers.autostarts(name):
        stopper.start(name)
    else:
        report.log(f"{op}: Docker start skipped")

    if opts.archive:
        archives.archive(name, folder, settings, opts, report)
    report.log(f"\nEnd Time: {time.ctime()} [Elapsed {time.monotonic() - started:.0f} Seconds]\n{line}\n")


def rsync(source, target, excludes, opts, *extra):
    cmd = ["rsync", "-a", "-h", *extra]
    if opts.verbose:
        cmd.append("--progress")
    elif not opts.user_script:
        cmd.append("--info=progress2")
    if opts.dry_run:
        cmd.append("--dry-run")
    for pattern in excludes:
        cmd += ["--exclude", pattern]
    return shell.run(*cmd, f"{source}/", f"{target}/").returncode


def backup_flash(keep, opts, report):
    op = "[BACKUP FLASH]"
    if opts.dry_run:
        report.log(f"{op}: Skipped in a dry run")
        return
    report.log(f"{op}: Starting Flash Backup...")
    folder = opts.location / "Flash"
    folder.mkdir(parents=True, exist_ok=True)
    version = re.search(r'^version="(.*)"', Path("/etc/unraid-version").read_text(), re.M).group(1)
    target = folder / f"{os.uname().nodename}-v{version}-boot-backup-{time.strftime('%Y%m%d-%H%M')}.zip"
    if _write_flash_zip(target):
        archives.prune(folder, "*.zip", keep, opts.today)
    else:
        report.error(f"{op}: flash_backup failed")
    report.log(f"{op}: Flash Backup completed.")


def _write_flash_zip(target):
    partial = target.with_name(target.name + ".partial")
    try:
        with open(partial, "wb") as out:
            if shell.run(FLASH_BACKUP, stdout=out).returncode:
                return False
        with open(partial, "rb") as f:
            head = f.read(4096)
        if head.startswith(b"PK"):  # Unraid 7.4+ writes the zip to stdout
            partial.replace(target)
            return True
        printed = head.decode(errors="replace").replace("\n", "")  # older: writes it to / and prints its name
        if printed and Path("/", printed).is_file():
            shutil.move(Path("/", printed), target.parent)
            return True
        return False
    finally:
        partial.unlink(missing_ok=True)
