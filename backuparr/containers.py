"""Docker: which containers there are, what they use, stopping and starting them."""
import json
import re
import subprocess
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from . import shell
from .config import ConfigError

CACHE_APPDATA = Path("/mnt/cache/appdata")
USER_APPDATA = Path("/mnt/user/appdata")
USERPREFS = Path("/boot/config/plugins/dockerMan/userprefs.cfg")
AUTOSTART = Path("/var/lib/docker/unraid-autostart")


def names():
    return sorted(shell.output("docker", "ps", "-a", "--format", "{{.Names}}").split(), key=str.lower)


def in_unraid_order(found):
    """Order of Unraid's Docker page first, then the rest. Its file can still list removed containers."""
    prefs = USERPREFS.read_text() if USERPREFS.exists() else ""
    listed = [line.split('"')[1] for line in prefs.splitlines() if line.count('"') >= 2]
    first = [n for n in dict.fromkeys(listed) if n in found]
    return first + [n for n in found if n not in first]


def groups(names, depends_on):
    """Split into groups of containers that depend on each other; in each, what the others need comes first.
    depends_on: name -> list of names."""
    result = []
    for name in names:
        missing = [n for n in depends_on[name] if n not in names]
        if missing:
            raise ConfigError(f"[apps.{name}]: depends_on: there is no container {', '.join(missing)}")
        linked = [g for g in result if any(n in depends_on[name] or name in depends_on[n] for n in g)]
        result = [g for g in result if g not in linked] + [[n for g in linked for n in g] + [name]]
    try:
        return [list(TopologicalSorter({n: depends_on[n] for n in g}).static_order()) for g in result]
    except CycleError as e:
        raise ConfigError(f"depends_on goes in a circle: {' - '.join(e.args[1])}") from e


def inspect(name):
    """Return (docker's JSON as text, the same parsed)."""
    text = shell.output("docker", "inspect", name)
    return text, json.loads(text)[0]


def pick_source(name, mounts):
    """The one folder that is backed up: the appdata folder named after the container, else the appdata folder of a
    matching mount. Always the whole appdata/<folder>, because an app can mount several parts of it."""
    if (CACHE_APPDATA / name).is_dir():
        return USER_APPDATA / name
    appdata = [m["Source"] for m in mounts if "appdata/" in (m.get("Source") or "")]
    named = [s for s in appdata if name.lower() in s.lower()]
    return Path(re.match(r".*?appdata/[^/]+", (named or appdata)[0]).group()) if appdata else None


def using(folder, found):
    """Names of the containers that mount something in this appdata folder."""
    wanted = f"appdata/{folder.name}/"
    return [n for n in found if any(wanted in f"{m.get('Source')}/" for m in inspect(n)[1]["Mounts"])]


def autostarts(name):
    lines = AUTOSTART.read_text().splitlines() if AUTOSTART.exists() else []
    return name in {line.split()[0] for line in lines if line.strip()}


def is_running(name):
    return shell.output("docker", "container", "inspect", "-f", "{{.State.Running}}", name).strip() == "true"


class Stopper:
    """Stops and starts containers, and remembers which are stopped so they can always be started again."""

    def __init__(self, dry_run, report):
        self.dry_run, self.report = dry_run, report
        self.stopped = []

    def stop(self, name, timeout):
        self.report.log(f"[DOCKER STOP]: STOPPING {name} with timeout: {timeout}")
        if self.dry_run:
            return
        self.stopped.append(name)  # before the stop, so an abort during it still starts the container
        shell.run("docker", "stop", "-t", timeout, name, stdout=subprocess.DEVNULL)
        if is_running(name):
            self.report.warn(f"[DOCKER STOP]: {name} not stopped, trying again")
            shell.run("docker", "stop", "-t", 600, name, stdout=subprocess.DEVNULL)

    def start(self, name):
        self.report.log(f"[DOCKER START]: STARTING {name}", check=False)
        if self.dry_run:
            return
        for _ in range(2):
            if is_running(name):
                break
            shell.run("docker", "start", name, stdout=subprocess.DEVNULL)
        if name in self.stopped:
            self.stopped.remove(name)
        if not is_running(name):
            self.report.error(f"[DOCKER START]: {name} did not start")

    def start_stopped(self):
        """Last stopped, first started: a database before the apps that need it. One that fails doesn't stop the rest."""
        for name in reversed(self.stopped.copy()):
            try:
                self.start(name)
            except (OSError, subprocess.CalledProcessError) as e:
                self.report.error(f"[DOCKER START]: {name}: {e}")
