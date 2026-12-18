"""Run on Linux, from the repo folder: python3 -m unittest
docker, rsync, rclone and notify are faked; bash, find and tar are real."""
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
