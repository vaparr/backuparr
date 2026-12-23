"""Flags, the order of a run, and how it ends."""
import argparse
import datetime
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, archives, backup, config, containers, migrate, remote, restore
from .report import Aborted, Report

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="backuparr.sh", description="Back up Unraid docker appdata and the flash drive")

    p.add_argument("--version", action="version", version=f"backuparr {__version__}")

    def switch(flag, dest, text):
        p.add_argument(flag, dest=dest, action="store_true", help=text)

    switch("-d", "dry_run", "dry run")
    switch("-v", "verbose", "verbose")
    switch("-s", "skip_upload", "skip the OneDrive upload")
    switch("-a", "archive", "archive each live backup to a tgz")
    switch("-i", "incremental", "with -a, no new archive when nothing changed since the last one")
    switch("-c", "config_only", f"only create {config.CONFIG_NAME}")
    switch("-u", "user_script", "run from Unraid User Scripts: notifications, less output")
    switch("-f", "ignored", argparse.SUPPRESS)  # accepted and ignored, as before
    p.add_argument("-n", dest="only", metavar="docker", help="only back up this container, and those linked "
                                                               "to it by depends_on")
    p.add_argument("-b", dest="location", metavar="path", type=Path, default="/mnt/user/backup",
                   help="backup location (default: %(default)s)")
    p.add_argument("-o", dest="remote", metavar="remote", default="", help="OneDrive location (configure in rclone)")
    p.add_argument("-y", dest="keep_days", metavar="days", type=int,
                   help="days to keep archives and flash zips (default: 3)")
    p.add_argument("-r", dest="removed_days", metavar="days", type=int,
                   help="delete the backup folder of a removed container after this many days")
    r = p.add_argument_group("restore")
    r.add_argument("--restore", metavar="docker", help="put back this container's appdata; the current folder is kept "
                                                       "next to it")
    r.add_argument("--date", metavar="yyyy-mm-dd", type=datetime.date.fromisoformat, default=datetime.date.max,
                   help="the version of this day (default: the newest)")
    r.add_argument("--offsite", action="store_true", help="from the copy at -o instead of -b")
    r.add_argument("--to", metavar="folder", type=Path, help="only extract to this new folder")
    opts = p.parse_args(argv)
    if opts.offsite and not opts.remote:
        p.error("--offsite needs -o")
    if not opts.restore and (opts.offsite or opts.to or opts.date != datetime.date.max):
        p.error("--date, --offsite and --to need --restore")
    opts.today = datetime.date.today()  # fixed here, so a run past midnight keeps one date
    return opts


def load_config(opts, report):
    path = opts.location / config.CONFIG_NAME
    if not path.exists():
        return migrate.create(opts.location, opts.dry_run, report)
    changed = migrate.changed_since(opts.location)
    if changed:
        report.warn(f"[CONFIG]: changed after the move to {path} and ignored: {', '.join(changed)}")
    return config.load(path)


def back_up(opts, stopper, report):
    settings = load_config(opts, report)
    presets = config.load(config.PRESETS)
    if opts.config_only:
        return
    report.log(f"\n---- Backup Started [{time.ctime()}] ---- backuparr {__version__}\n")
    report.announce_start()
    if not opts.only and not opts.dry_run:
        report.gatus = settings["gatus"]

    names = containers.names()
    apps = {n: config.settings_for(n, settings, presets, opts.keep_days) for n in names}
    groups = containers.groups(containers.in_unraid_order(names), {n: app.depends_on for n, app in apps.items()})
    if opts.only:
        groups = [g for g in groups if opts.only.lower() in map(str.lower, g)]
        if not groups:
            report.warn(f"Could not find {opts.only}. Run docker ps -a command to check.")
    else:
        backup.backup_flash(config.flash_settings(settings, opts.keep_days), opts, report)

    done = {}  # appdata folders already backed up in this run
    for group in groups:
        try:
            backup.backup_group(group, apps, opts, stopper, report, done)
        except (OSError, subprocess.CalledProcessError) as e:  # one app's problem doesn't stop the others
            report.error(f"[BACKUP DOCKER]: {', '.join(group)}: {e}")
        finally:
            stopper.start_stopped()

    if opts.removed_days is not None and not opts.only:
        archives.cleanup_removed(names, opts.removed_days, opts, report)
    if opts.archive and not opts.only and not opts.dry_run:
        restore.check_one(opts, report, settings["check"])
    report.log(f"---- Backup Complete [{time.ctime()}] ----\n")
    if opts.remote and not opts.dry_run and not opts.skip_upload:
        remote.upload(opts, report)


def main(argv=None):
    """Run, always start a container we stopped, report. Returns 0 = fine, 1 = errors, 255 = stopped early."""
    opts = parse_args(argv)
    report = Report(opts.user_script)
    stopper = containers.Stopper(opts.dry_run, report)
    started = time.monotonic()

    def on_signal(number, _frame):
        raise Aborted(signal.Signals(number).name)

    for s in SIGNALS:
        signal.signal(s, on_signal)
    failure = None
    try:
        (restore.restore if opts.restore else back_up)(opts, stopper, report)
    except (Exception, Aborted) as e:
        failure = f"{type(e).__name__}: {e}"
    for s in SIGNALS:  # nothing may interrupt the restart
        signal.signal(s, signal.SIG_IGN)
    stopper.start_stopped()

    seconds = int(time.monotonic() - started)
    took = f"{seconds // 3600:02d} hours {seconds // 60 % 60:02d} minutes, {seconds % 60:02d} seconds"
    report.push_result(failure or "; ".join(report.errors), seconds)
    if failure:
        report.notify("[Backuparr Failed]", f"Script exited abnormally after {took}. {failure}", "alert")
        return 255
    if report.errors:
        report.notify("[Backuparr Failed]", f"Script finished with {len(report.errors)} error(s) after {took}.", "alert")
        return 1
    report.notify("[Backuparr Successful]", f"Script exited normally after {took}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
