"""The .tgz archives: making them, pruning them, and removing the backups of containers that are gone."""
import datetime
import re
import shutil
import time

from . import shell

DAY = 86400


def archive(name, folder, keep, opts, report):
    op, live, archives = "[ARCHIVE]", folder / "Live", folder / "Archive"
    target = archives / f"{name}-{opts.today}.tgz"
    if opts.dry_run:
        report.log(f"{op}: Would archive to {target} unless unchanged")
        return
    archives.mkdir(exist_ok=True)
    for leftover in archives.glob("*.partial"):
        leftover.unlink()

    manifest_file = archives / ".manifest"
    manifest = fingerprint(live) if opts.incremental else None
    last = newest(archives)
    if manifest and last and manifest_file.exists() and manifest_file.read_text().strip() == manifest:
        report.log(f"{op}: Skipped. Unchanged since {last.name}")
    elif target.exists():
        report.log(f"{op}: Skipped. Archive exists for {opts.today}.")
    else:
        report.log(f"{op}: Archiving to {target}. This may take some time...")
        partial = target.with_name(target.name + ".partial")
        if shell.run("tar", "-czf", partial, "-C", live, ".").returncode:
            partial.unlink(missing_ok=True)
            report.error(f"{op}: tar failed for {name}")
        else:
            partial.replace(target)
            if manifest:
                manifest_file.write_text(manifest + "\n")
    prune(archives, "*.tgz", keep, opts.today)


def fingerprint(live):
    """Path, size, mtime and mode of everything in Live. Same command as the shell version, so its .manifest files
    stay valid."""
    command = r"set -o pipefail; find . -mindepth 1 -printf '%P\t%s\t%T@\t%m\n' | sort | md5sum | cut -f 1 -d ' '"
    return shell.run("bash", "-c", command, cwd=live, check=True, capture_output=True, text=True).stdout.strip()


def date_of(path):
    """The date in an archive's or flash zip's name, else that of its last change."""
    found = re.findall(r"(\d{4})-?(\d\d)-?(\d\d)", path.name)
    try:
        return datetime.date(*map(int, found[-1]))
    except (IndexError, ValueError):
        return datetime.date.fromtimestamp(path.stat().st_mtime)


def newest(folder, pattern="*.tgz", until=datetime.date.max):
    """The archive that was current on that day."""
    return max((p for p in folder.glob(pattern) if date_of(p) <= until), key=lambda p: (date_of(p), p.name),
               default=None)


def age(path):
    """Whole days since the last change, as find -mtime counts them."""
    return (time.time() - path.lstat().st_mtime) // DAY


def days_to_keep(keep, today):
    """The last keep_days days, the last keep_weeks Sundays and the last day of each of the last keep_months months."""
    day = datetime.timedelta(days=1)
    days = [today - n * day for n in range((keep.keep_days or 1) + 1)]
    sunday = today - today.isoweekday() % 7 * day
    days += [sunday - 7 * n * day for n in range(keep.keep_weeks)]
    end = today
    for _ in range(keep.keep_months):
        end = end.replace(day=1) - day
        days.append(end)
    return days


def prune(folder, pattern, keep, today):
    """Keep the archive that was current on each day to keep. An unchanged app gets no new archive, so its last one can
    be old and still be the version from yesterday: the archive's own age says nothing."""
    wanted = {newest(folder, pattern, day) for day in days_to_keep(keep, today)}
    for path in folder.glob(pattern):
        if path not in wanted and date_of(path) <= today:
            path.unlink()


def describe(keep):
    return f"{keep.keep_days or 1} days, {keep.keep_weeks} weeks, {keep.keep_months} months"


def cleanup_removed(names, days, opts, report):
    """Delete the backups of containers that no longer exist, once nothing in them is newer than this many days."""
    op = "[CLEANUP]"
    if not names:
        report.warn(f"{op}: Docker returned no containers. Skipping cleanup.")
        return
    for folder in sorted((opts.location / "Docker").glob("*/")):
        if folder.name in names or folder.is_symlink():
            continue
        if any(age(path) < days for pattern in ("*", "*/*") for path in folder.glob(pattern)):
            if opts.verbose:
                report.log(f"{op}: {folder.name}: container removed, keeping its backup for now")
            continue
        what = "Would delete" if opts.dry_run else "Deleting"
        report.log(f"{op}: {what} {folder} (container removed, no backup in {days} days)")
        if not opts.dry_run:
            try:
                shutil.rmtree(folder)
            except OSError as e:
                report.error(f"{op}: could not delete {folder}: {e}")
