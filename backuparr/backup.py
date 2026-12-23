"""Back up the appdata of containers, and the flash drive."""
import contextlib
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import archives, containers, shell
from .config import Settings

FLASH_BACKUP = "/usr/local/emhttp/webGui/scripts/flash_backup"

# Never backed up, for any app. Only patterns that fit apps in general and are always safe to lose; the rest belongs in
# the settings of one app. No "cache/" at any depth: that is also a common name for folders with program code.
EXCLUDE = ["profile/lock", "log/", "Log/", "logs/", "Logs/", "*.log", "log.txt", "*.log.*", "*.pid", "*.sample",
           "*.lock", "/lock", "/cache/", ".cache/", "tmp/", "*.tmp", "__pycache__/"]
# Left for the second copy, when the container is stopped: these change while it runs
EXCLUDE_WHILE_RUNNING = ["*.db", "*.xml", "*.dat", "*.dat.old", "*.db-*", "*.ini", "*.conf", "*.json", "*.ejs",
                         "BT_backup/", "databases/", "*.sqlite*"]


OP, LINE = "[BACKUP DOCKER]", "=" * 65


@dataclass
class Job:
    """One container of a group."""
    name: str
    settings: Settings
    folder: Path
    running: bool
    source: Path | None  # None: nothing to copy

    @property
    def live(self):
        return self.folder / "Live"


def backup_group(names, apps, opts, stopper, report, done=None):
    """Back up containers that depend on each other (usually there is just one) from one moment: copy while they run,
    stop them all, copy what changed, start them, archive. names: what the others need comes first.
    done: appdata folder name -> container, for the whole run, so a folder that several containers use is copied once."""
    started = time.monotonic()
    done = {} if done is None else done
    if len(names) > 1:
        report.log(f"{LINE}\nTogether, because of depends_on: {', '.join(names)}")
    jobs = []
    for name in names:
        with one_app(name, report):
            job = prepare(name, apps[name], opts, report)
            owner = job.source and folder_owner(job.source.name, name, apps, done)
            if owner:
                report.log(f"{OP}: {job.source} is backed up with {owner}, not again for {name}. To restore it, use "
                           f"--restore {owner}\n")
                job.source = None
            elif job.source:
                done[job.source.name] = name
            jobs.append(job)
    failed = [name for name in names if name not in {job.name for job in jobs}]

    stopping = set()
    for job in jobs:
        without = stopping.intersection(job.settings.depends_on)
        if not job.running or not (job.source or without):
            continue
        needed_by = [name for name in failed if job.name in apps[name].depends_on]
        if needed_by:  # we don't know whether they run, so they may need it
            report.warn(f"{OP}: Not stopping {job.name}: {', '.join(needed_by)} needs it and could not be prepared")
            continue
        if job.settings.stop_timeout:
            stopping.add(job.name)
        elif without:
            report.warn(f"{OP}: {job.name} keeps running without {', '.join(without)}, because its stop_timeout is 0")

    for job in jobs:
        if job.source and job.settings.pre_backup:
            with one_app(job.name, report):
                pre_backup(job, opts, report)

    for job in jobs:
        if not job.source:
            continue
        if job.name in stopping:
            report.log(f"{OP}: RSYNC RUN 1 - before docker stop: {job.name}")
            if rsync(job.source, job.live, EXCLUDE + EXCLUDE_WHILE_RUNNING + job.settings.exclude, opts):
                report.warn(f"{OP}: RSYNC RUN 1 failed for {job.name}")
        else:
            report.log(f"{OP}: Not stopping {job.name}: running is {job.running}, "
                       f"timeout is {job.settings.stop_timeout}")
    for job in reversed(jobs):
        if job.name in stopping:
            stopper.stop(job.name, job.settings.stop_timeout)

    copied = []
    for job in jobs:  # each starts right after its own copy, so a database is up before the apps that need it
        if job.source:
            with one_app(job.name, report):
                copy_stopped(job, opts, report)
                copied.append(job)
        if job.name in stopping or job.source and (job.settings.force_start or containers.autostarts(job.name)):
            stopper.start(job.name)
        elif job.source:
            report.log(f"{OP}: Docker start skipped: {job.name}")

    for job in copied if opts.archive else []:
        with one_app(job.name, report):
            archives.archive(job.name, job.folder, job.settings, opts, report)
    report.log(f"\nEnd Time: {time.ctime()} [Elapsed {time.monotonic() - started:.0f} Seconds]\n{LINE}\n")


def folder_owner(folder, name, apps, done):
    """The container that backs up this appdata folder, if it isn't this one: the one named after the folder (so
    --restore takes the obvious name), else the first that got to it in this run."""
    named = [n for n in apps if n.lower() == folder.lower() and apps[n].backup]
    if named:
        return None if name in named else named[0]
    return done.get(folder)


@contextlib.contextmanager
def one_app(name, report):
    """One app's problem doesn't stop the others in its group."""
    try:
        yield
    except (OSError, subprocess.CalledProcessError) as e:
        report.error(f"{OP}: {name}: {e}")


def prepare(name, settings, opts, report):
    """Save the container's configuration and find out what to copy."""
    report.log(f"{LINE}\nDocker: {name} [Start Time: {time.ctime()}]\n{LINE}")
    details, info = containers.inspect(name)
    job = Job(name, settings, opts.location / "Docker" / name, info["State"]["Running"], None)
    if not opts.dry_run:
        job.folder.mkdir(parents=True, exist_ok=True)
        shell.write_atomic(job.folder / f"{name}-dockerconfig.json", details)

    if not settings.backup:
        report.log(f"{OP}: Skipping Docker {name}\n")
        return job
    source = containers.pick_source(name, info["Mounts"])
    if source is None or not source.is_dir():
        report.warn(f"Could not find {source or f'a source path for {name}'}\n")
        return job
    if not opts.dry_run:
        job.live.mkdir(exist_ok=True)
        os.utime(job.live)  # -r reads this as the time of the last backup
    job.source = source
    report.log(f"Source Path:  {source}\nDest Path:    {job.live}\nRunning:      {job.running}\n"
               f"Stop Timeout: {settings.stop_timeout}\nExcludes:     {settings.exclude}\n"
               f"Keep:         {archives.describe(settings)}\n")
    return job


def pre_backup(job, opts, report):
    """The app's own command, such as a database dump into its appdata folder, before anything is copied or stopped.
    A failure is an error, but the files are still copied."""
    command = job.settings.pre_backup
    if opts.dry_run:
        report.log(f"{OP}: Would run pre_backup for {job.name}: {command}")
        return
    report.log(f"{OP}: pre_backup for {job.name}: {command}")
    started = time.monotonic()
    if shell.run("bash", "-c", command).returncode:
        report.error(f"{OP}: pre_backup failed for {job.name}; its files are copied anyway")
    else:
        report.log(f"{OP}: pre_backup done in {time.monotonic() - started:.0f} Seconds")


def copy_stopped(job, opts, report):
    report.log(f"{OP}: RSYNC RUN 2 - after docker stop: {job.name}")
    rc = rsync(job.source, job.live, EXCLUDE + job.settings.exclude, opts, "--delete", "--delete-excluded")
    if rc == 24:  # normal for an app that keeps running
        report.warn(f"{OP}: RSYNC RUN 2: some source files vanished during the copy")
    elif rc:
        report.error(f"{OP}: RSYNC RUN 2 failed for {job.name}")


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
