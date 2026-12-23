"""Run on Linux, from the repo folder: python3 -m unittest
docker, rsync, rclone and notify are faked; bash, find and tar are real."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from backuparr.__main__ import parse_args
from backuparr.archives import DAY
from backuparr.report import Report


class Base(unittest.TestCase):
    """A temporary backup location."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.report = QuietReport()

    def opts(self, *flags):
        return parse_args(["-b", str(self.root), *flags])

    def old_conf(self, name, text):
        folder = self.root / "Docker" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}-backup.conf").write_text(text)

    def aged(self, path, days):
        """A file last changed this many days (and a minute) ago."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        set_age(path, days)
        return path


def set_age(path, days):
    then = time.time() - days * DAY - 60
    os.utime(path, (then, then))


class QuietReport(Report):
    def __init__(self):
        super().__init__()
        self.lines = []

    def log(self, message="", check=True):
        self.lines.append(str(message))


class FakeShell:
    """Stands in for shell.run: records commands and tracks whether the one container, 'a', is running."""

    def __init__(self, running=True, rsync=0):
        self.running, self.rsync, self.calls = running, rsync, []

    def __call__(self, *cmd, **kwargs):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        text, rc = "", 0
        if cmd[:2] == ["docker", "ps"]:
            text = "a\n"
        elif cmd[:2] == ["docker", "inspect"]:
            text = '[{"Mounts": [], "State": {"Running": %s}}]' % str(self.running).lower()
        elif cmd[:3] == ["docker", "container", "inspect"]:
            text = str(self.running).lower()
        elif cmd[:2] == ["docker", "stop"]:
            self.running = False
        elif cmd[:2] == ["docker", "start"]:
            self.running = True
        elif cmd[0] == "rsync":
            rc = self.rsync(cmd) if callable(self.rsync) else self.rsync
        return subprocess.CompletedProcess(cmd, rc, text, "")

    def did(self, *start):
        return [c for c in self.calls if c[:len(start)] == list(start)]


class FakeGroup(FakeShell):
    """The same for several containers. broken: 'docker start' has no effect on these."""

    def __init__(self, *names, broken=(), rsync=0, mounts=None):
        super().__init__(rsync=rsync)
        self.states, self.broken, self.mounts = dict.fromkeys(names, True), broken, mounts or {}

    def __call__(self, *cmd, **kwargs):
        name = str(cmd[-1])
        if name in self.states:
            self.running = self.states[name]
        done = super().__call__(*cmd, **kwargs)
        if name in self.states and not (cmd[1] == "start" and name in self.broken):
            self.states[name] = self.running
        if cmd[:2] == ("docker", "ps"):
            done.stdout = "\n".join(self.states)
        elif cmd[:2] == ("docker", "inspect") and name in self.mounts:
            done.stdout = json.dumps([{"Mounts": [{"Source": m} for m in self.mounts[name]],
                                       "State": {"Running": self.running}}])
        return done

    def story(self):
        """What happened to which container, in short: copy, stop, final (copy), start."""
        words = []
        for c in self.calls:
            if c[0] == "rsync":
                words.append(f"{'final' if '--delete' in c else 'copy'} {c[-1].split('/')[-3]}")
            elif c[1] in ("stop", "start"):
                words.append(f"{c[1]} {c[-1]}")
        return words
