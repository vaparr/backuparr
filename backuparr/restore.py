"""Put an app back from an archive, and check that archives can be put back."""
import contextlib
import shutil
import sqlite3
import time
from pathlib import Path

from . import archives, containers, shell
from .remote import RCLONE


class RestoreError(Exception):
    pass


def restore(opts, stopper, report):
    """Extract next to the appdata folder first, so the app is only down for two renames."""
    op, name = "[RESTORE]", opts.restore
    target = opts.to
    if target is None:
        names = containers.names()
        if name not in names:
            raise RestoreError(f"there is no container {name}: create it first, or extract with --to")
        info = containers.inspect(name)[1]
        target = containers.pick_source(name, info["Mounts"])
        if target is None:
            raise RestoreError(f"{name} has no appdata folder")
    elif target.exists():
        raise RestoreError(f"{target} already exists")

    with find_archive(name, opts, report) as archive:
        report.log(f"{op}: {name} from {archive} to {target}")
        if opts.dry_run:
            return
        fresh = target.with_name(f"{target.name}.restoring")
        shutil.rmtree(fresh, ignore_errors=True)
        try:
            extract(archive, fresh)
            if opts.to:
                fresh.rename(target)
                return
            swap(name, info["State"]["Running"], target, fresh, stopper, report)
        finally:
            shutil.rmtree(fresh, ignore_errors=True)
    others = [n for n in containers.using(target, names) if n != name]
    if others:
        report.warn(f"{op}: these also use {target} and need a restart to see the restored files: {', '.join(others)}")


def swap(name, running, target, fresh, stopper, report):
    op = "[RESTORE]"
    if running:
        stopper.stop(name, 30)
        if containers.is_running(name):
            raise RestoreError(f"{name} can't be stopped")
    old = target.with_name(f"{target.name}.before-restore-{time.strftime('%Y%m%d-%H%M%S')}")
    if target.exists():
        target.rename(old)
    try:
        fresh.rename(target)
    except BaseException:
        if old.exists():
            old.rename(target)
        raise
    report.log(f"{op}: the previous files are in {old}. Delete that folder when all is well; it also has what the "
               "backup leaves out")
    stopper.start_stopped()


@contextlib.contextmanager
def find_archive(name, opts, report):
    """The archive that was current on --date. An off-site one is downloaded, and deleted afterwards."""
    folder = opts.location / "Docker" / name / "Archive"
    if not opts.offsite:
        archive = archives.newest(folder, until=opts.date)
        if archive is None:
            raise RestoreError(f"no archive in {folder} for that date")
        yield archive
        return
    remote = f"{opts.remote}/Docker/{name}/Archive"
    listed = shell.run(RCLONE, "lsf", "--include", "*.tgz", remote, capture_output=True, text=True)
    found = [p for p in map(Path, listed.stdout.splitlines()) if archives.date_of(p) <= opts.date]
    if not found:
        raise RestoreError(f"no archive in {remote} for that date {listed.stderr.strip()}")
    chosen = max(found, key=archives.date_of)
    with scratch(opts.location) as temporary:
        report.log(f"[RESTORE]: downloading {remote}/{chosen}")
        if shell.run(RCLONE, "copyto", f"{remote}/{chosen}", temporary / chosen).returncode:
            raise RestoreError("download failed")
        yield temporary / chosen


@contextlib.contextmanager
def scratch(location):
    folder = location / ".scratch"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def extract(archive, folder):
    folder.mkdir()
    if shell.run("tar", "-xzf", archive, "-C", folder).returncode:
        raise RestoreError(f"{archive} can't be extracted")


def check_one(opts, report, settings=None):
    """Check one app's newest archive, another app every day. settings: the [check] table of backuparr.toml."""
    settings = settings or {}
    if not settings.get("enabled", True):
        report.log("[CHECK]: off ([check] enabled = false)")
        return
    found = [a for a in (archives.newest(f) for f in sorted((opts.location / "Docker").glob("*/Archive"))) if a]
    max_gb = settings.get("max_gb", 0)
    if max_gb:
        too_big = [a for a in found if a.stat().st_size > max_gb * 1024 ** 3]
        if too_big:
            report.log(f"[CHECK]: not checked, over {max_gb} GB: {', '.join(a.name for a in too_big)}")
        found = [a for a in found if a not in too_big]
    if found:
        check(found[opts.today.toordinal() % len(found)], opts.location, report)


def check(archive, location, report):
    """Extract it and let SQLite check the databases in it."""
    op = "[CHECK]"
    with scratch(location) as folder:
        try:
            extract(archive, folder / "files")
        except RestoreError as e:
            report.error(f"{op}: {e}")
            return
        files = [p for p in (folder / "files").rglob("*") if p.is_file() and not p.is_symlink()]
        databases = [p for p in files if is_sqlite(p)]
        problems = {p.name: found for p in databases if (found := sqlite_problem(p))}
    for database, problem in problems.items():
        report.error(f"{op}: {archive.name}: {database}: {problem}")
    if not problems:
        report.log(f"{op}: {archive.name} is fine: {len(files)} files, {len(databases)} databases")


def is_sqlite(path):
    with open(path, "rb") as f:
        return f.read(16) == b"SQLite format 3\0"


def sqlite_problem(path):
    """None if the database is fine, or uses extensions that only the app itself has."""
    try:
        with contextlib.closing(sqlite3.connect(path)) as db:
            result = db.execute("PRAGMA quick_check(1)").fetchone()[0]
        return None if result == "ok" else result
    except sqlite3.OperationalError as e:
        return None if any(s in str(e) for s in ("no such module", "unknown tokenizer", "no such collation")) else str(e)
    except sqlite3.DatabaseError as e:
        return str(e)
