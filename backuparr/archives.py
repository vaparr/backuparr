"""The .tgz archives: making them, expiring them, and removing the backups of containers that are gone."""
import shutil
import time

from . import shell

DAY = 86400


def archive(name, folder, keep_days, opts, report):
    op, live, archives = "[ARCHIVE]", folder / "Live", folder / "Archive"
    target = archives / f"{name}-{opts.today}.tgz"
    keep_days = keep_days or 1
    if opts.dry_run:
        report.log(f"{op}: Would archive to {target} unless unchanged")
        return
    archives.mkdir(exist_ok=True)
    for leftover in archives.glob("*.partial"):
        leftover.unlink()
    if not opts.incremental:
        expire(archives, "*.tgz", keep_days)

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
    if opts.incremental:  # an app that doesn't change keeps its last archive
        expire(archives, "*.tgz", keep_days, keep=newest(archives))


def fingerprint(live):
    """Path, size, mtime and mode of everything in Live. Same command as the shell version, so its .manifest files
    stay valid."""
    command = r"set -o pipefail; find . -mindepth 1 -printf '%P\t%s\t%T@\t%m\n' | sort | md5sum | cut -f 1 -d ' '"
    return shell.run("bash", "-c", command, cwd=live, check=True, capture_output=True, text=True).stdout.strip()


def newest(archives):
    return max(archives.glob("*.tgz"), key=lambda p: p.stat().st_mtime, default=None)


def age(path):
    """Whole days since the last change, as find -mtime counts them."""
    return (time.time() - path.lstat().st_mtime) // DAY


def expire(folder, pattern, days, keep=None):
    for path in folder.glob(pattern):
        if path != keep and age(path) > days:
            path.unlink()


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
