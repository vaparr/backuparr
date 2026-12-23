import datetime
import json
import sqlite3
import subprocess
from unittest import mock

from backuparr import containers, restore, shell

from . import Base

REAL_RUN = shell.run


class Restore(Base):
    def setUp(self):
        super().setUp()
        self.appdata = self.root / "appdata" / "a"
        self.appdata.mkdir(parents=True)
        self.archives = self.root / "Docker" / "a" / "Archive"
        self.archives.mkdir(parents=True)
        for version, date in (("old", "2026-01-01"), ("new", "2026-02-01")):
            (self.appdata / "f").write_text(version)
            self.pack(date)
        (self.appdata / "f").write_text("current")
        self.running = True
        for name, value in (("run", self.run_command),):
            patch = mock.patch.object(shell, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def pack(self, date):
        subprocess.run(["tar", "-czf", self.archives / f"a-{date}.tgz", "-C", self.appdata, "."], check=True)

    def run_command(self, *cmd, **kwargs):
        """Docker and rclone are faked, tar is real."""
        cmd = [str(c) for c in cmd]
        text = ""
        if cmd[0] == "tar":
            return REAL_RUN(*cmd, **kwargs)
        if cmd[1] == "ps":
            text = "a\nother\n"
        elif cmd[1] == "inspect":
            text = json.dumps([{"Mounts": [{"Source": f"{self.appdata}/sub"}], "State": {"Running": self.running}}])
        elif cmd[1] == "container":
            text = str(self.running).lower()
        elif cmd[1] in ("stop", "start"):
            self.running = cmd[1] == "start"
        elif cmd[1] == "lsf":
            text = "\n".join(p.name for p in self.archives.iterdir())
        elif cmd[1] == "copyto":
            return REAL_RUN("cp", self.archives / cmd[2].rsplit("/", 1)[1], cmd[3])
        return subprocess.CompletedProcess(cmd, 0, text, "")

    def restore(self, *flags):
        opts = self.opts("--restore", "a", *flags)
        restore.restore(opts, containers.Stopper(opts.dry_run, self.report), self.report)

    def test_replaces_the_files_and_keeps_the_old_ones(self):
        self.restore()
        self.assertEqual((self.appdata / "f").read_text(), "new")
        aside, = self.appdata.parent.glob("a.before-restore-*")
        self.assertEqual((aside / "f").read_text(), "current")
        self.assertEqual(len(list(self.appdata.parent.iterdir())), 2)
        self.assertTrue(self.running)
        self.assertIn("other", self.report.lines[-1])

    def test_date_picks_the_version_of_that_day(self):
        self.restore("--date", "2026-01-20")
        self.assertEqual((self.appdata / "f").read_text(), "old")
        with self.assertRaises(restore.RestoreError):
            self.restore("--date", "2025-12-31")

    def test_offsite_to_a_folder(self):
        self.restore("--offsite", "-o", "remote:x", "--to", str(self.root / "out"))
        self.assertEqual((self.root / "out" / "f").read_text(), "new")
        self.assertEqual((self.appdata / "f").read_text(), "current")
        self.assertFalse((self.root / ".scratch").exists())
        with self.assertRaises(restore.RestoreError):
            self.restore("--to", str(self.root / "out"))

    def test_broken_archive_changes_nothing(self):
        (self.archives / "a-2026-03-01.tgz").write_bytes(b"nope")
        with self.assertRaises(restore.RestoreError):
            self.restore()
        self.assertEqual((self.appdata / "f").read_text(), "current")
        self.assertEqual([p.name for p in self.appdata.parent.iterdir()], ["a"])
        self.assertTrue(self.running)

    def test_dry_run(self):
        self.restore("-d")
        self.assertEqual((self.appdata / "f").read_text(), "current")

    def test_check_finds_a_damaged_database(self):
        database = self.appdata / "x.db"
        with sqlite3.connect(database) as db:
            db.execute("create table t (v)")
            db.executemany("insert into t values (?)", [("x" * 500,)] * 200)
        db.close()
        self.pack("2026-03-01")
        opts = self.opts()
        restore.check_one(opts, self.report)
        self.assertEqual(self.report.errors, [])
        self.assertIn("1 databases", self.report.lines[-1])
        content = bytearray(database.read_bytes())
        content[4096:40000] = b"\xff" * (40000 - 4096)
        database.write_bytes(content)
        self.pack("2026-03-02")
        restore.check_one(opts, self.report)
        self.assertEqual(len(self.report.errors), 1)
        (self.archives / "a-2026-03-03.tgz").write_bytes(b"nope")
        restore.check_one(opts, self.report)
        self.assertEqual(len(self.report.errors), 2)

    def test_check_can_be_off_or_limited(self):
        opts, checked = self.opts(), []
        with mock.patch.object(restore, "check", lambda archive, *_: checked.append(archive.name)):
            restore.check_one(opts, self.report, {"enabled": False})
            self.assertEqual(checked, [])
            restore.check_one(opts, self.report, {"max_gb": 1})
            self.assertEqual(checked, ["a-2026-02-01.tgz"])
            real_stat = restore.Path.stat

            def big(path, *args, **kwargs):  # only the archives look big; folders must stay folders for glob
                found = real_stat(path, *args, **kwargs)
                if path.suffix != ".tgz":
                    return found
                return mock.Mock(st_size=2 * 1024 ** 3, st_mode=found.st_mode, st_mtime=found.st_mtime)
            with mock.patch.object(restore.Path, "stat", big):
                restore.check_one(opts, self.report, {"max_gb": 1})
        self.assertEqual(checked, ["a-2026-02-01.tgz"])
        self.assertIn("over 1 GB: a-2026-02-01.tgz", self.report.lines[-1])

    def test_rotation_reaches_every_app(self):
        for name in ("b", "c"):
            folder = self.root / "Docker" / name / "Archive"
            folder.mkdir(parents=True)
            (folder / f"{name}-2026-01-01.tgz").touch()
        opts, seen = self.opts(), set()
        with mock.patch.object(restore, "check", lambda archive, *_: seen.add(archive.name[0])):
            for _ in range(3):
                restore.check_one(opts, self.report)
                opts.today += datetime.timedelta(days=1)
        self.assertEqual(seen, {"a", "b", "c"})
