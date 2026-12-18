#!/usr/bin/env python3
"""Back up Unraid docker appdata and the flash drive. Started by backuparr.sh; see README.md."""
import argparse
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_NAME = "backuparr.toml"
CACHE_APPDATA = Path("/mnt/cache/appdata")
USER_APPDATA = Path("/mnt/user/appdata")
USERPREFS = Path("/boot/config/plugins/dockerMan/userprefs.cfg")
AUTOSTART = Path("/var/lib/docker/unraid-autostart")
NOTIFY = "/usr/local/emhttp/webGui/scripts/notify"
FLASH_BACKUP = "/usr/local/emhttp/webGui/scripts/flash_backup"
RCLONE = "/usr/sbin/rclone"
DAY = 86400

# Never backed up, for any app
EXCLUDE = ["profile/lock", "log/", "Log/", "logs/", "Logs/", "*.log", "log.txt", "*.log.*", "*.pid", "*.sample",
           "*.lock", "/lock"]
# Left for the second copy, when the container is stopped: these change while it runs
EXCLUDE_WHILE_RUNNING = ["*.db", "*.xml", "*.dat", "*.dat.old", "*.db-*", "*.ini", "*.conf", "*.json", "*.ejs",
                         "BT_backup/", "databases/", "*.sqlite*"]


class ConfigError(Exception):
    pass


class Aborted(BaseException):
    """Raised by a signal, or when the process that started us has died."""


# ---------------------------------------------------------------- settings

@dataclass
class Settings:
    backup: bool = True
    stop_timeout: int = 30  # seconds before docker kills it; 0 = don't stop the container
    force_start: bool = False  # start it afterwards even if it wasn't running
    keep_days: int = 3
    exclude: list[str] = field(default_factory=list)


APP_KEYS = {"backup": bool, "stop_timeout": int, "force_start": bool, "keep_days": int, "exclude": list}
DEFAULT_KEYS = ("stop_timeout", "keep_days")


def parse_config(text, source):
    """Parse and validate. Anything unexpected is an error: a typo must not silently change what is backed up."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{source}: {e}") from e
    unknown = set(data) - {"defaults", "apps"}
    if unknown:
        raise ConfigError(f"{source}: unknown section {', '.join(sorted(unknown))}")
    defaults, apps = data.get("defaults", {}), data.get("apps", {})
    if not isinstance(defaults, dict) or not isinstance(apps, dict):
        raise ConfigError(f"{source}: 'defaults' and 'apps' must be tables")
    _check(defaults, DEFAULT_KEYS, f"{source} [defaults]")
    for name, values in apps.items():
        if not isinstance(values, dict):
            raise ConfigError(f"{source}: apps.{name} must be a table")
        _check(values, APP_KEYS, f"{source} [apps.{name}]")
    return {"defaults": defaults, "apps": apps}


def _check(values, allowed, where):
    for key, value in values.items():
        if key not in allowed:
            raise ConfigError(f"{where}: unknown setting '{key}'")
        if type(value) is not APP_KEYS[key]:
            raise ConfigError(f"{where}: '{key}' must be {APP_KEYS[key].__name__}")
        if APP_KEYS[key] is int and value < 0:
            raise ConfigError(f"{where}: '{key}' can't be negative")
        if key == "exclude" and not all(isinstance(v, str) and v for v in value):
            raise ConfigError(f"{where}: 'exclude' must be a list of non-empty strings")


def settings_for(name, config, presets, keep_days=None):
    """App settings > -y > [defaults] > built-in. An [apps.X] table replaces the preset for X, even if empty."""
    values = dict(config["defaults"])
    if keep_days is not None:
        values["keep_days"] = keep_days
    values.update(config["apps"].get(name, presets["apps"].get(name, {})))
    return Settings(**values)


# ---------------------------------------------------------------- migration from <app>-backup.conf

OLD_NAMES = ("TIMEOUT", "BACKUP", "FORCESTART", "ARCHIVE_DAYS", "EXCLUDES")
# The old files were sourced by the old script, so bash has to read them. Prints set variables, NUL-separated.
READ_CONF = r"""
set -f
D_NAME=$2
unset TIMEOUT BACKUP FORCESTART ARCHIVE_DAYS EXCLUDES
. "$1" >/dev/null
for v in TIMEOUT BACKUP FORCESTART ARCHIVE_DAYS; do
    [ -n "${!v+x}" ] && printf '%s\0%s\0' "$v" "${!v}"
done
for e in "${EXCLUDES[@]}"; do printf 'EXCLUDES\0%s\0' "$e"; done
exit 0
"""


def read_old_conf(path, name):
    """Return (settings, comments worth keeping, names of variables we don't know) of one old conf file."""
    syntax = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    if syntax.returncode:
        raise ConfigError(f"{path}: {syntax.stderr.strip()}")
    out = subprocess.run(["bash", "-c", READ_CONF, "bash", str(path), name], capture_output=True, check=True).stdout
    parts = out.decode(errors="surrogateescape").split("\0")[:-1]
    old, excludes = {}, []
    for key, value in zip(parts[::2], parts[1::2]):
        if key == "EXCLUDES":
            if value:
                excludes.append(value)
        elif value:
            old[key] = value

    settings = {}
    try:
        if "BACKUP" in old:
            settings["backup"] = old["BACKUP"] == "true"
        if "TIMEOUT" in old:
            settings["stop_timeout"] = int(old["TIMEOUT"])
        if "FORCESTART" in old:
            settings["force_start"] = old["FORCESTART"] != "false"
        if "ARCHIVE_DAYS" in old:
            settings["keep_days"] = int(old["ARCHIVE_DAYS"])
    except ValueError as e:
        raise ConfigError(f"{path}: {e}") from e
    if excludes:
        settings["exclude"] = excludes

    text = path.read_text(errors="replace")
    unknown = sorted(set(re.findall(r"^\s*(?:export\s+)?([A-Za-z_]\w*)\+?=", text, re.M)) - set(OLD_NAMES))
    return settings, own_comments(text), unknown


def own_comments(text):
    """Comments somebody wrote: not the template's, and not a commented-out setting."""
    template = {"docker timeout before force kill. Set to 0 to not stop the docker when backing it up",
                "false will prevent the docker from being backed up. Default True",
                "true will start the docker even if it wasnt running when the backup started",
                "Per Docker Excludes", "Number of Archive tarred backups"}
    found = [line.strip().lstrip("#").strip() for line in text.splitlines() if line.strip().startswith("#")]
    return [c for c in found if c and c not in template and not re.match(rf"({'|'.join(OLD_NAMES)})=", c)]


def migrate(backup_root):
    """Build the text of backuparr.toml from every old conf file. Returns (text, notes). Writes nothing."""
    apps, comments, notes = {}, {}, []
    for path in sorted((backup_root / "Docker").glob("*/*-backup.conf"), key=lambda p: p.parent.name.lower()):
        name = path.parent.name
        if path.name != f"{name}-backup.conf":
            continue
        settings, own, unknown = read_old_conf(path, name)
        if unknown:
            notes.append(f"{path}: not carried over, unknown: {', '.join(unknown)}")
        if settings:
            apps[name] = settings
            comments[name] = own
        elif own:
            notes.append(f"{path}: sets nothing, comments not carried over: {' / '.join(own)}")
    text = render_config(apps, comments)
    if parse_config(text, "migrated config")["apps"] != apps:
        raise ConfigError("migration check failed: the new file doesn't give the same settings as the old ones")
    return text, notes


def render_config(apps, comments):
    lines = ["# backuparr settings. Only exceptions are listed: an app that isn't here gets the defaults",
             "# (or its preset from presets.toml). Settings: backup, stop_timeout, force_start, keep_days, exclude.",
             "# stop_timeout = 0 backs the app up without stopping it. See README.md.", "",
             "[defaults]", "# stop_timeout = 30", "# keep_days = 3  (the -y flag overrides this)"]
    for name, settings in apps.items():
        key = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else _toml(name)
        lines += ["", *(f"# {c}" for c in comments.get(name, [])), f"[apps.{key}]"]
        lines += [f"{k} = {_toml(v)}" for k, v in settings.items()]
    return "\n".join(lines) + "\n"


def _toml(value):
    # JSON's strings, numbers, booleans and flat lists are valid TOML
    return json.dumps(value, ensure_ascii=False)


def load_config(backup_root, dry_run, log):
    """Read backuparr.toml, creating it from the old conf files on the first run."""
    path = backup_root / CONFIG_NAME
    if path.exists():
        newer = [p.name for p in (backup_root / "Docker").glob("*/*-backup.conf")
                 if p.stat().st_mtime > path.stat().st_mtime]
        if newer:
            log(f"[WARNING] [CONFIG]: changed after the move to {path} and ignored: {', '.join(sorted(newer))}")
        return parse_config(path.read_text(), path)

    text, notes = migrate(backup_root)
    for note in notes:
        log(f"[WARNING] [CONFIG]: {note}")
    if dry_run:
        log(f"[CONFIG]: Would create {path}:\n{text}")
    else:
        backup_root.mkdir(parents=True, exist_ok=True)
        write_atomic(path, text)
        log(f"[CONFIG]: Created {path} from the old conf files, which are no longer used")
    return parse_config(text, path)


def write_atomic(path, text):
    tmp = path.with_name(path.name + ".partial")
    tmp.write_text(text)
    tmp.replace(path)


# ---------------------------------------------------------------- docker

def run(*cmd, **kwargs):
    return subprocess.run([str(c) for c in cmd], **kwargs)


def output(*cmd):
    return run(*cmd, check=True, capture_output=True, text=True).stdout


def container_names():
    return sorted(output("docker", "ps", "-a", "--format", "{{.Names}}").split(), key=str.lower)


def in_unraid_order(names, userprefs):
    """Order of Unraid's Docker page first, then the rest. The file can still list removed containers."""
    listed = [line.split('"')[1] for line in userprefs.splitlines() if line.count('"') >= 2]
    first = [n for n in dict.fromkeys(listed) if n in names]
    return first + [n for n in names if n not in first]


def pick_source(name, mounts):
    """The one folder that is backed up: the appdata folder named after the container, else a matching mount."""
    if (CACHE_APPDATA / name).is_dir():
        return USER_APPDATA / name
    appdata = [m["Source"] for m in mounts if "appdata/" in (m.get("Source") or "")]
    named = [s for s in appdata if name.lower() in s.lower()]
    return Path((named or appdata)[0]) if appdata else None


# ---------------------------------------------------------------- the backup

def older_than(path, days):
    """Same as find -mtime +days: whole days, so 14 means 15 x 24 hours or more."""
    return (time.time() - path.stat().st_mtime) // DAY > days


class Backuparr:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.b)
        self.errors = 0
        self.stopped = None
        self.parent = os.getppid()
        self.today = datetime.date.today().isoformat()
        self.start = time.monotonic()

    # -- output

    def log(self, message="", check=True):
        try:
            print(message, flush=True)
        except OSError:  # whoever was reading is gone; keep going, a container may need starting
            sys.stdout = open(os.devnull, "w")
        if check and os.getppid() != self.parent:
            raise Aborted("the process that started backuparr has died")

    def warn(self, message):
        self.log(f"[WARNING] {message}")

    def error(self, message):
        self.errors += 1
        self.notify("Backuparr Error", message, "alert")

    def notify(self, subject, text, level):
        self.log(f"{'[ERROR] ' if level == 'alert' else ''}{subject} - {text}", check=False)
        if self.args.u and os.path.exists(NOTIFY):
            run(NOTIFY, "-e", "[Backuparr]", "-s", subject, "-d", text, "-i", level)

    # -- containers

    def is_running(self, name):
        return output("docker", "container", "inspect", "-f", "{{.State.Running}}", name).strip() == "true"

    def stop(self, name, timeout):
        self.log(f"[DOCKER STOP]: STOPPING {name} with timeout: {timeout}")
        if self.args.d:
            return
        self.stopped = name  # before the stop, so an abort during it still starts the container
        run("docker", "stop", "-t", timeout, name, stdout=subprocess.DEVNULL)
        if self.is_running(name):
            self.warn(f"[DOCKER STOP]: {name} not stopped, trying again")
            run("docker", "stop", "-t", 600, name, stdout=subprocess.DEVNULL)

    def start_container(self, name):
        self.log(f"[DOCKER START]: STARTING {name}", check=False)
        if self.args.d:
            return
        for _ in range(2):
            if self.is_running(name):
                break
            run("docker", "start", name, stdout=subprocess.DEVNULL)
        self.stopped = None
        if not self.is_running(name):
            self.error(f"[DOCKER START]: {name} did not start")

    def rsync(self, source, target, excludes, *extra):
        cmd = ["rsync", "-a", "-h", *extra]
        if self.args.v:
            cmd.append("--progress")
        elif not self.args.u:
            cmd.append("--info=progress2")
        if self.args.d:
            cmd.append("--dry-run")
        for pattern in excludes:
            cmd += ["--exclude", pattern]
        return run(*cmd, f"{source}/", f"{target}/").returncode

    def backup_app(self, name, settings):
        started = time.monotonic()
        op = "[BACKUP DOCKER]"
        self.log("=" * 65)
        self.log(f"Docker: {name} [Start Time: {time.ctime()}]")
        self.log("=" * 65)

        folder = self.root / "Docker" / name
        live = folder / "Live"
        details = output("docker", "inspect", name)
        info = json.loads(details)[0]
        if not self.args.d:
            folder.mkdir(parents=True, exist_ok=True)
            write_atomic(folder / f"{name}-dockerconfig.json", details)

        if not settings.backup:
            self.log(f"{op}: Skipping Docker {name}\n")
            return
        source = pick_source(name, info["Mounts"])
        if source is None or not source.is_dir():
            self.warn(f"Could not find a source path for {name}" if source is None else f"Could not find {source}")
            self.log()
            return
        if not self.args.d:
            live.mkdir(exist_ok=True)
            os.utime(live)  # -r reads this as the time of the last backup

        running = info["State"]["Running"]
        timeout = settings.stop_timeout
        self.log(f"Source Path:  {source}\nDest Path:    {live}\nRunning:      {running}\nStop Timeout: {timeout}")
        self.log(f"Excludes:     {settings.exclude}\nKeep Days:    {settings.keep_days}\n")

        excludes = EXCLUDE + settings.exclude
        if running and timeout:
            self.log(f"{op}: RSYNC RUN 1 - before docker stop")
            if self.rsync(source, live, EXCLUDE + EXCLUDE_WHILE_RUNNING + settings.exclude):
                self.warn(f"{op}: RSYNC RUN 1 failed")
            self.stop(name, timeout)
        else:
            self.log(f"{op}: Not stopping: running is {running}, timeout is {timeout}")

        self.log(f"{op}: RSYNC RUN 2 - after docker stop")
        rc = self.rsync(source, live, excludes, "--delete", "--delete-excluded")
        if rc == 24:  # normal for an app that keeps running
            self.warn(f"{op}: RSYNC RUN 2: some source files vanished during the copy")
        elif rc:
            self.error(f"{op}: RSYNC RUN 2 failed for {name}")

        if settings.force_start or (running and timeout) or name in autostart_names():
            self.start_container(name)
        else:
            self.log(f"{op}: Docker start skipped")

        if self.args.a:
            self.archive(name, folder, settings.keep_days)
        self.log(f"\nEnd Time: {time.ctime()} [Elapsed {time.monotonic() - started:.0f} Seconds]\n{'=' * 65}\n")

    def archive(self, name, folder, keep_days):
        op, live = "[ARCHIVE]", folder / "Live"
        archives = folder / "Archive"
        target = archives / f"{name}-{self.today}.tgz"
        keep_days = keep_days or 1
        if self.args.d:
            self.log(f"{op}: Would archive to {target} unless unchanged")
            return
        archives.mkdir(exist_ok=True)
        for leftover in archives.glob("*.partial"):
            leftover.unlink()
        if not self.args.i:
            expire(archives, "*.tgz", keep_days)

        manifest_file = archives / ".manifest"
        manifest = fingerprint(live) if self.args.i else None
        last = newest(archives)
        if manifest and last and manifest_file.exists() and manifest_file.read_text().strip() == manifest:
            self.log(f"{op}: Skipped. Unchanged since {last.name}")
        elif target.exists():
            self.log(f"{op}: Skipped. Archive exists for {self.today}.")
        else:
            self.log(f"{op}: Archiving to {target}. This may take some time...")
            partial = target.with_name(target.name + ".partial")
            if run("tar", "-czf", partial, "-C", live, ".").returncode:
                partial.unlink(missing_ok=True)
                self.error(f"{op}: tar failed for {name}")
            else:
                partial.replace(target)
                if manifest:
                    manifest_file.write_text(manifest + "\n")
        if self.args.i:  # an app that doesn't change keeps its last archive
            expire(archives, "*.tgz", keep_days, keep=newest(archives))

    # -- everything else

    def backup_flash(self):
        op = "[BACKUP FLASH]"
        if self.args.d:
            self.log(f"{op}: Skipped in a dry run")
            return
        self.log(f"{op}: Starting Flash Backup...")
        folder = self.root / "Flash"
        folder.mkdir(parents=True, exist_ok=True)
        version = re.search(r'^version="(.*)"', Path("/etc/unraid-version").read_text(), re.M).group(1)
        target = folder / f"{os.uname().nodename}-v{version}-boot-backup-{time.strftime('%Y%m%d-%H%M')}.zip"
        partial = target.with_name(target.name + ".partial")
        done = False
        with open(partial, "wb") as out:
            rc = run(FLASH_BACKUP, stdout=out).returncode
        if rc == 0:
            with open(partial, "rb") as f:
                head = f.read(4096)
            if head.startswith(b"PK"):  # Unraid 7.4+ writes the zip to stdout
                partial.replace(target)
                done = True
            else:  # older: writes the zip to / and prints its name
                printed = head.decode(errors="replace").replace("\n", "")
                if printed and Path("/", printed).is_file():
                    shutil.move(Path("/", printed), folder)
                    done = True
        partial.unlink(missing_ok=True)
        if done:
            expire(folder, "*.zip", self.args.y if self.args.y is not None else self.default_keep_days)
        else:
            self.error(f"{op}: flash_backup failed")
        self.log(f"{op}: Flash Backup completed.")

    def cleanup_removed(self, names):
        """Delete the backups of containers that no longer exist, once nothing in them is newer than -r days."""
        op, days = "[CLEANUP]", self.args.r
        if not names:
            self.warn(f"{op}: Docker returned no containers. Skipping cleanup.")
            return
        for folder in sorted((self.root / "Docker").glob("*/")):
            if folder.name in names or folder.is_symlink():
                continue
            if any((time.time() - p.lstat().st_mtime) // DAY < days
                   for pattern in ("*", "*/*") for p in folder.glob(pattern)):
                if self.args.v:
                    self.log(f"{op}: {folder.name}: container removed, keeping its backup for now")
                continue
            why = f"(container removed, no backup in {days} days)"
            self.log(f"{op}: {'Would delete' if self.args.d else 'Deleting'} {folder} {why}")
            if not self.args.d:
                try:
                    shutil.rmtree(folder)
                except OSError as e:
                    self.error(f"{op}: could not delete {folder}: {e}")

    def upload(self):
        cmd = [RCLONE, "sync", "--exclude", "Live/**", "--onedrive-chunk-size", "70M", "--retries", "3",
               "--checkers", "16", "--transfers", "6", "--fast-list", "--copy-links"]
        if not self.args.u:
            cmd += ["-v", "--progress"]
        cmd += [str(self.root), self.args.o]
        self.log(f"---- Starting Onedrive upload [{time.ctime()}] ----\n\n[RCLONE]: {' '.join(cmd)}")
        if run(*cmd).returncode:
            self.error("[RCLONE]: rclone failed")
        self.log(f"\n---- Onedrive upload Complete [{time.ctime()}] ----\n")

    def main(self):
        args = self.args
        config = load_config(self.root, args.d, self.log)
        presets = parse_config((HERE / "presets.toml").read_text(), "presets.toml")
        self.default_keep_days = Settings(**config["defaults"]).keep_days
        if args.c:
            return
        self.log(f"\n---- Backup Started [{time.ctime()}] ----\n")
        if os.path.exists(NOTIFY):
            run(NOTIFY, "-s", "Backuparr", "-d", "Backup of appdata starting.")

        names = container_names()
        if args.n:
            chosen = [n for n in names if n.lower() == args.n.lower()]
            if not chosen:
                self.warn(f"Could not find {args.n}. Run docker ps -a command to check.")
        else:
            self.backup_flash()
            chosen = in_unraid_order(names, USERPREFS.read_text() if USERPREFS.exists() else "")
        for name in chosen:
            try:
                self.backup_app(name, settings_for(name, config, presets, args.y))
            except (OSError, subprocess.CalledProcessError) as e:
                self.error(f"[BACKUP DOCKER]: {name}: {e}")
            finally:
                self.restart_stopped()
        if args.r is not None and not args.n:
            self.cleanup_removed(names)
        self.log(f"---- Backup Complete [{time.ctime()}] ----\n")
        if args.o and not args.d and not args.s:
            self.upload()

    def restart_stopped(self):
        if self.stopped:
            self.start_container(self.stopped)

    def execute(self):
        """Run, always start a container we stopped, report. 0 = fine, 1 = errors, 255 = stopped early."""
        def on_signal(number, _frame):
            raise Aborted(signal.Signals(number).name)
        caught = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
        for s in caught:
            signal.signal(s, on_signal)
        failure = None
        try:
            self.main()
        except (Exception, Aborted) as e:
            failure = f"{type(e).__name__}: {e}"
        for s in caught:
            signal.signal(s, signal.SIG_IGN)
        try:
            self.restart_stopped()
        except (OSError, subprocess.CalledProcessError) as e:
            self.error(f"[DOCKER START]: {self.stopped}: {e}")
        seconds = int(time.monotonic() - self.start)
        took = f"{seconds // 3600:02d} hours {seconds // 60 % 60:02d} minutes, {seconds % 60:02d} seconds"
        if failure:
            self.notify("[Backuparr Failed]", f"Script exited abnormally after {took}. {failure}", "alert")
            return 255
        if self.errors:
            self.notify("[Backuparr Failed]", f"Script finished with {self.errors} error(s) after {took}.", "alert")
            return 1
        self.notify("[Backuparr Successful]", f"Script exited normally after {took}.", "normal")
        return 0


def autostart_names():
    return {line.split()[0] for line in AUTOSTART.read_text().splitlines() if line.strip()} \
        if AUTOSTART.exists() else set()


def newest(archives):
    return max(archives.glob("*.tgz"), key=lambda p: p.stat().st_mtime, default=None)


def expire(folder, pattern, days, keep=None):
    for path in folder.glob(pattern):
        if path != keep and older_than(path, days):
            path.unlink()


def fingerprint(live):
    """Path, size, mtime and mode of everything in Live. Same command as the shell version, so its .manifest files
    stay valid."""
    command = r"set -o pipefail; find . -mindepth 1 -printf '%P\t%s\t%T@\t%m\n' | sort | md5sum | cut -f 1 -d ' '"
    return run("bash", "-c", command, cwd=live, check=True, capture_output=True, text=True).stdout.strip()


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="backuparr.sh", description="Back up Unraid docker appdata and the flash drive")
    p.add_argument("-d", action="store_true", help="dry run")
    p.add_argument("-v", action="store_true", help="verbose")
    p.add_argument("-s", action="store_true", help="skip the OneDrive upload")
    p.add_argument("-a", action="store_true", help="archive each live backup to a tgz")
    p.add_argument("-i", action="store_true", help="with -a, no new archive when nothing changed since the last one")
    p.add_argument("-c", action="store_true", help=f"only create {CONFIG_NAME}")
    p.add_argument("-u", action="store_true", help="run from Unraid User Scripts: notifications, less output")
    p.add_argument("-f", action="store_true", help=argparse.SUPPRESS)  # accepted and ignored, as before
    p.add_argument("-n", metavar="docker", help="only back up this container")
    p.add_argument("-b", metavar="path", default="/mnt/user/backup", help="backup location (default: %(default)s)")
    p.add_argument("-o", metavar="remote", default="", help="OneDrive location (configure in rclone)")
    p.add_argument("-y", metavar="days", type=int, help="days to keep archives and flash zips (default: 3)")
    p.add_argument("-r", metavar="days", type=int,
                   help="delete the backup folder of a removed container after this many days")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(Backuparr(parse_args()).execute())
