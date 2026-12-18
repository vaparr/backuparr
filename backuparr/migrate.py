"""Create backuparr.toml from the <name>-backup.conf files of the shell version."""
import json
import re
import subprocess

from . import config, shell
from .config import CONFIG_NAME, ConfigError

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
TEMPLATE_COMMENTS = {
    "docker timeout before force kill. Set to 0 to not stop the docker when backing it up",
    "false will prevent the docker from being backed up. Default True",
    "true will start the docker even if it wasnt running when the backup started",
    "Per Docker Excludes", "Number of Archive tarred backups"}


def create(root, dry_run, report):
    """Write backuparr.toml (not in a dry run) and return its settings."""
    path = root / CONFIG_NAME
    text, notes = convert(root)
    for note in notes:
        report.warn(f"[CONFIG]: {note}")
    if dry_run:
        report.log(f"[CONFIG]: Would create {path}:\n{text}")
    else:
        root.mkdir(parents=True, exist_ok=True)
        shell.write_atomic(path, text)
        report.log(f"[CONFIG]: Created {path}. Old <name>-backup.conf files are no longer used")
    return config.parse(text, path)


def changed_since(root):
    """Old files edited after the move: the change has no effect, so the user should hear about it."""
    moved = (root / CONFIG_NAME).stat().st_mtime
    return sorted(p.name for p in old_files(root) if p.stat().st_mtime > moved)


def old_files(root):
    found = (root / "Docker").glob("*/*-backup.conf")
    return sorted((p for p in found if p.name == f"{p.parent.name}-backup.conf"), key=lambda p: p.name.lower())


def convert(root):
    """Return (text of backuparr.toml, notes for the user). Writes nothing."""
    apps, comments, notes = {}, {}, []
    for path in old_files(root):
        name = path.parent.name
        settings, own, unknown = read_old(path, name)
        if unknown:
            notes.append(f"{path}: not carried over, unknown: {', '.join(unknown)}")
        if settings:
            apps[name] = settings
            comments[name] = own
        elif own:
            notes.append(f"{path}: sets nothing, comments not carried over: {' / '.join(own)}")
    text = render(apps, comments)
    if config.parse(text, "migrated config")["apps"] != apps:
        raise ConfigError("migration check failed: the new file doesn't give the same settings as the old ones")
    return text, notes


def read_old(path, name):
    """Return (settings, comments worth keeping, names of variables we don't know) of one old file."""
    syntax = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    if syntax.returncode:
        raise ConfigError(f"{path}: {syntax.stderr.strip()}")
    out = subprocess.run(["bash", "-c", READ_CONF, "bash", str(path), name], capture_output=True, check=True).stdout
    parts = out.decode(errors="surrogateescape").split("\0")[:-1]
    pairs = [(key, value) for key, value in zip(parts[::2], parts[1::2]) if value]
    old = {key: value for key, value in pairs if key != "EXCLUDES"}
    excludes = [value for key, value in pairs if key == "EXCLUDES"]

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
    found = [line.strip().lstrip("#").strip() for line in text.splitlines() if line.strip().startswith("#")]
    return [c for c in found
            if c and c not in TEMPLATE_COMMENTS and not re.match(rf"({'|'.join(OLD_NAMES)})=", c)]


def render(apps, comments):
    lines = ["# backuparr settings. Only exceptions are listed: an app that isn't here gets the defaults",
             "# (or its preset from presets.toml). Settings: backup, stop_timeout, force_start, exclude,",
             "# keep_days, keep_weeks, keep_months.",
             "# stop_timeout = 0 backs the app up without stopping it. See README.md.", "",
             "[defaults]", "# stop_timeout = 30", "# keep_days = 3  (the -y flag overrides this)",
             "# keep_weeks = 0", "# keep_months = 0"]
    for name, settings in apps.items():
        key = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else _toml(name)
        lines += ["", *(f"# {c}" for c in comments.get(name, [])), f"[apps.{key}]"]
        lines += [f"{k} = {_toml(v)}" for k, v in settings.items()]
    return "\n".join(lines) + "\n"


def _toml(value):
    # JSON's strings, numbers, booleans and flat lists are valid TOML
    return json.dumps(value, ensure_ascii=False)
